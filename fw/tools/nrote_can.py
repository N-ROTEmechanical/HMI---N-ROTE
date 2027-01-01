#!/usr/bin/env python3
"""
Servisní nástroj pro CAN moduly N-ROTE (oživení na stole, SocketCAN).

  pip install python-can
  sudo ip link set can0 up type can bitrate 500000

  ./nrote_can.py scan                      # LSS fastscan: najde moduly bez adresy
  ./nrote_can.py assign --serial 0x1234ABCD --product 1 --node 20
  ./nrote_can.py scene 20 2 --brightness 200
  ./nrote_can.py lamps 40 1 2 0 3
  ./nrote_can.py sdo-read 20 0x1018 4
  ./nrote_can.py sdo-write 20 0x2000 2 30 --size 2 --save
  ./nrote_can.py identify 20 10
  ./nrote_can.py master                    # heartbeat node 1 + SYNC + výpis TPDO (simulace reTerminalu)
"""
import argparse
import struct
import time

import can

VENDOR = 0x4E524F54
LSS_TX, LSS_RX = 0x7E5, 0x7E4
PRODUCTS = {1: "light", 2: "button", 3: "touch"}


def bus(args):
    return can.Bus(interface="socketcan", channel=args.channel)


def lss(b, data, wait=0.05):
    b.send(can.Message(arbitration_id=LSS_TX, data=bytes(data).ljust(8, b"\0"), is_extended_id=False))
    end = time.time() + wait
    while time.time() < end:
        m = b.recv(timeout=end - time.time())
        if m and m.arbitration_id == LSS_RX:
            return m.data
    return None


def fastscan(b):
    def ack(idn, bit, sub, nxt):
        return lss(b, [0x51, *struct.pack("<I", idn), bit, sub, nxt]) is not None

    if not ack(0, 0x80, 0, 0):
        return None
    ident = []
    for sub in range(4):
        v = 0
        for bit in range(31, -1, -1):
            if not ack(v, bit, sub, sub):
                v |= 1 << bit
        if not ack(v, 0, sub, (sub + 1) & 3):
            return None
        ident.append(v)
    return ident


def cmd_scan(args):
    b = bus(args)
    found = []
    while True:
        ident = fastscan(b)
        if not ident:
            break
        print(f"modul: vendor={ident[0]:#x} typ={PRODUCTS.get(ident[1], ident[1])} rev={ident[2]:#x} serial={ident[3]:#010x}")
        found.append(ident)
        lss(b, [0x04, 0], wait=0)   # zpět do waiting; bez adresy se objeví znovu -> ukončit
        break
    if not found:
        print("žádný modul bez adresy")


def cmd_assign(args):
    b = bus(args)
    for cs, v in zip((0x40, 0x41, 0x42, 0x43), (VENDOR, args.product, args.revision, args.serial)):
        r = lss(b, [cs, *struct.pack("<I", v)], wait=0.05 if cs == 0x43 else 0.0)
    if not r or r[0] != 0x44:
        raise SystemExit("modul nenalezen (switch selective)")
    r = lss(b, [0x11, args.node])
    if not r or r[1] != 0:
        raise SystemExit("node-ID odmítnuto")
    r = lss(b, [0x17], wait=0.3)
    if not r or r[1] != 0:
        raise SystemExit("uložení selhalo")
    lss(b, [0x04, 0], wait=0)
    print(f"node-ID {args.node} uloženo")


def sdo(b, node, data, timeout=0.5):
    b.send(can.Message(arbitration_id=0x600 + node, data=bytes(data), is_extended_id=False))
    end = time.time() + timeout
    while time.time() < end:
        m = b.recv(timeout=end - time.time())
        if m and m.arbitration_id == 0x580 + node:
            if m.data[0] == 0x80:
                raise SystemExit(f"SDO abort {struct.unpack('<I', bytes(m.data[4:8]))[0]:#010x}")
            return m.data
    raise SystemExit("SDO bez odpovědi")


def cmd_sdo_read(args):
    b = bus(args)
    r = sdo(b, args.node, [0x40, args.index & 0xFF, args.index >> 8, args.sub, 0, 0, 0, 0])
    print(hex(struct.unpack("<I", bytes(r[4:8]))[0]))


def sdo_write(b, node, index, sub, value, size):
    cmd = {1: 0x2F, 2: 0x2B, 4: 0x23}[size]
    sdo(b, node, [cmd, index & 0xFF, index >> 8, sub, *struct.pack("<I", value)])


def cmd_sdo_write(args):
    b = bus(args)
    sdo_write(b, args.node, args.index, args.sub, args.value, args.size)
    if args.save:
        sdo_write(b, args.node, 0x1010, 1, 0x65766173, 4)
    print("OK")


def cmd_scene(args):
    b = bus(args)
    b.send(can.Message(arbitration_id=0x200 + args.node,
                       data=[args.scene, args.brightness, 1 if args.restart else 0, 0], is_extended_id=False))


def cmd_lamps(args):
    b = bus(args)
    b.send(can.Message(arbitration_id=0x200 + args.node, data=args.modes, is_extended_id=False))


def cmd_identify(args):
    sdo_write(bus(args), args.node, 0x2F00, 0, args.seconds, 2)


def cmd_master(args):
    b = bus(args)
    b.send(can.Message(arbitration_id=0x000, data=[0x01, 0], is_extended_id=False))
    last_hb = last_sync = 0.0
    while True:
        now = time.time()
        if now - last_hb >= 0.25:
            b.send(can.Message(arbitration_id=0x701, data=[0x05], is_extended_id=False))
            last_hb = now
        if now - last_sync >= 0.1:
            b.send(can.Message(arbitration_id=0x080, data=[], is_extended_id=False))
            last_sync = now
        m = b.recv(timeout=0.02)
        if not m:
            continue
        cid, node = m.arbitration_id & 0x780, m.arbitration_id & 0x7F
        if cid == 0x180:
            print(f"TPDO1 node {node}: {m.data.hex(' ')}")
        elif cid == 0x080 and node:
            print(f"EMCY node {node}: {m.data.hex(' ')}")
        elif cid == 0x700 and m.data[0] == 0:
            print(f"boot-up node {node}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--channel", default="can0")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("scan").set_defaults(f=cmd_scan)
    a = s.add_parser("assign")
    a.add_argument("--serial", type=lambda x: int(x, 0), required=True)
    a.add_argument("--product", type=int, required=True)
    a.add_argument("--revision", type=lambda x: int(x, 0), default=0x00000001)
    a.add_argument("--node", type=int, required=True)
    a.set_defaults(f=cmd_assign)
    r = s.add_parser("sdo-read")
    r.add_argument("node", type=int); r.add_argument("index", type=lambda x: int(x, 0)); r.add_argument("sub", type=int)
    r.set_defaults(f=cmd_sdo_read)
    w = s.add_parser("sdo-write")
    w.add_argument("node", type=int); w.add_argument("index", type=lambda x: int(x, 0)); w.add_argument("sub", type=int)
    w.add_argument("value", type=lambda x: int(x, 0)); w.add_argument("--size", type=int, default=4, choices=(1, 2, 4))
    w.add_argument("--save", action="store_true")
    w.set_defaults(f=cmd_sdo_write)
    sc = s.add_parser("scene")
    sc.add_argument("node", type=int); sc.add_argument("scene", type=int)
    sc.add_argument("--brightness", type=int, default=255); sc.add_argument("--restart", action="store_true")
    sc.set_defaults(f=cmd_scene)
    la = s.add_parser("lamps")
    la.add_argument("node", type=int); la.add_argument("modes", type=int, nargs=4)
    la.set_defaults(f=cmd_lamps)
    i = s.add_parser("identify")
    i.add_argument("node", type=int); i.add_argument("seconds", type=int)
    i.set_defaults(f=cmd_identify)
    s.add_parser("master").set_defaults(f=cmd_master)
    args = p.parse_args()
    args.f(args)


if __name__ == "__main__":
    main()
