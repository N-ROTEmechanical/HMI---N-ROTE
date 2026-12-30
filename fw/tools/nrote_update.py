#!/usr/bin/env python3
"""
Aktualizace FW modulů N-ROTE po CAN (reTerminal nebo PC s převodníkem USB-CAN).

  pip install python-can
  ./nrote_update.py info                          # moduly na sběrnici a jejich FW
  ./nrote_update.py flash nrote-light.nfw --node 10
  ./nrote_update.py flash nrote-light.nfw --all   # všechny moduly daného typu, po jednom

Služba nrote-core může běžet dál, SocketCAN zvládne víc programů najednou.
Stroj musí stát: modul během nahrávání (asi 5-10 s) nesvítí a neposílá tlačítka.
Převodník USB-CAN: --interface slcan --channel /dev/tty.usbmodem1 --bitrate 500000
"""
import argparse
import os
import struct
import sys
import time

import can

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_image import PRODUCTS, parse  # noqa: E402


class UpdateError(Exception):
    pass


class SdoAbort(UpdateError):
    def __init__(self, code):
        super().__init__(f"modul odmítl požadavek (SDO abort 0x{code:08X})")
        self.code = code


class Module:
    def __init__(self, bus, node):
        self.bus, self.node = bus, node

    def _req(self, data, timeout=1.0):
        while self.bus.recv(timeout=0) is not None:         # zahodit staré rámce
            pass
        self.bus.send(can.Message(arbitration_id=0x600 + self.node, data=bytes(data).ljust(8, b"\0"),
                                  is_extended_id=False))
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            m = self.bus.recv(timeout=left)
            if m and m.arbitration_id == 0x580 + self.node and not m.is_extended_id and len(m.data) == 8:
                if m.data[0] == 0x80:
                    raise SdoAbort(struct.unpack("<I", bytes(m.data[4:8]))[0])
                return bytes(m.data)
        raise UpdateError(f"modul {self.node} neodpovídá")

    def read(self, index, sub, timeout=1.0):
        r = self._req(struct.pack("<BHB", 0x40, index, sub), timeout)
        if r[1:4] != struct.pack("<HB", index, sub):
            raise UpdateError("odpověď na jiný požadavek")
        return int.from_bytes(r[4:8 - ((r[0] >> 2) & 3)], "little")

    def control(self, cmd):
        self._req(struct.pack("<BHBB", 0x2F, 0x1F51, 1, cmd))

    def in_app(self):
        """True = běží aplikace, False = zavaděč."""
        try:
            return self.read(0x1F51, 1) == 1
        except SdoAbort:
            raise UpdateError("modul má starý FW bez zavaděče, nejdřív ho jednou nahraj přes USB") from None

    def wait(self, app, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            time.sleep(0.2)
            try:
                if (self.read(0x1F51, 1, 0.3) == 1) == app:
                    return True
            except UpdateError:
                pass
        return False

    def transfer(self, img, progress):
        self._req(struct.pack("<BHBI", 0x21, 0x1F50, 1, len(img)))
        toggle = 0
        for off in range(0, len(img), 7):
            part = img[off:off + 7]
            last = off + 7 >= len(img)
            r = self._req(bytes([toggle << 4 | (7 - len(part)) << 1 | last]) + part)
            if r[0] != 0x20 | toggle << 4:
                raise UpdateError("chyba přenosu")
            toggle ^= 1
            progress(min(off + 7, len(img)), len(img))

    def info(self):
        out = {"node": self.node, "type": PRODUCTS.get(self.read(0x1018, 2), "?")}
        try:
            out["app"] = self.read(0x1F51, 1) == 1
            out["crc"] = self.read(0x1F56, 1)
        except SdoAbort:
            out["app"] = None                               # starý FW bez zavaděče
        v = self.read(0x1018, 3)
        out["version"] = f"{v >> 16}.{v & 0xFFFF}"
        if out["app"]:
            out["build"] = f"{self.read(0x2001, 7):08x}"
        return out


def update(bus, node, img, progress=lambda done, total: None, force=False, retries=3):
    """Nahraje obraz do modulu. Vrací 'updated' nebo 'same', při chybě vyhodí UpdateError."""
    meta = parse(img)
    m = Module(bus, node)
    product = m.read(0x1018, 2)
    if product != meta["product"]:
        raise UpdateError(f"FW je pro typ {meta['type']}, modul {node} je {PRODUCTS.get(product, product)}")
    if m.in_app():
        if m.read(0x1F56, 1) == meta["crc"] and not force:
            return "same"
        m.control(0)
        if not m.wait(False, 3):
            raise UpdateError("modul nepřešel do zavaděče")
    for attempt in range(retries):
        try:
            m.transfer(img, progress)
            break
        except UpdateError as e:
            if attempt == retries - 1:
                try:
                    m.control(1)                            # zpět do původního FW
                except UpdateError:
                    pass
                raise UpdateError(f"přenos se nepovedl ({e}), v modulu zůstal původní FW") from None
            time.sleep(0.3)
    m.control(1)
    if not m.wait(True, 10):
        raise UpdateError("nahráno, ale nový FW nenaběhl")
    time.sleep(2)                                           # nespadne hned po startu?
    if not m.in_app() or m.read(0x1F56, 1) != meta["crc"]:
        raise UpdateError("nový FW po startu spadl, modul čeká v zavaděči na jiný")
    return "updated"


def scan(bus, seconds=1.5):
    """Adresy modulů podle heartbeatu."""
    nodes, end = set(), time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        m = bus.recv(timeout=left)
        if m and not m.is_extended_id and 0x701 < m.arbitration_id <= 0x77F:
            nodes.add(m.arbitration_id - 0x700)
    return sorted(nodes)


def cmd_info(bus, args):
    nodes = [args.node] if args.node else scan(bus)
    if not nodes:
        print("Na sběrnici není žádný modul s adresou.")
    for n in nodes:
        try:
            i = Module(bus, n).info()
        except UpdateError as e:
            print(f"{n:3}: {e}")
            continue
        state = {True: f"běží, sestavení {i.get('build')}", False: "v zavaděči, čeká na FW",
                 None: "starý FW bez zavaděče (jednou nahrát přes USB)"}[i["app"]]
        print(f"{n:3}: {i['type']:6} FW {i['version']}, {state}")


def cmd_flash(bus, args):
    img = open(args.file, "rb").read()
    try:
        meta = parse(img)
    except ValueError as e:
        sys.exit(str(e))
    if args.node:
        nodes = args.node
    else:
        nodes = []
        for n in scan(bus):
            try:
                if Module(bus, n).read(0x1018, 2) == meta["product"]:
                    nodes.append(n)
            except UpdateError:
                pass
    if not nodes:
        sys.exit(f"Na sběrnici není žádný modul typu {meta['type']}.")
    print(f"FW {meta['type']} {meta['version']} ({meta['build']}) do modulů: {', '.join(map(str, nodes))}")
    if not args.yes and input("Stroj stojí? Napiš ano: ").strip().lower() not in ("ano", "a"):
        sys.exit("Zrušeno.")
    failed = 0
    for n in nodes:
        def bar(done, total, n=n):
            if done == total or done % 700 < 7:
                print(f"\r  modul {n}: {100 * done // total:3} %", end="", flush=True)
        try:
            r = update(bus, n, img, bar, args.force)
            print(f"\r  modul {n}: " + ("hotovo, nový FW běží" if r == "updated" else "už tento FW má"))
        except UpdateError as e:
            failed += 1
            print(f"\r  modul {n}: CHYBA: {e}")
    if failed:
        sys.exit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--interface", default="socketcan")
    p.add_argument("--channel", default="can0")
    p.add_argument("--bitrate", type=int, help="jen pro převodníky, u can0 ji nastavuje systém")
    s = p.add_subparsers(dest="cmd", required=True)
    i = s.add_parser("info")
    i.add_argument("--node", type=int)
    i.set_defaults(f=cmd_info)
    f = s.add_parser("flash")
    f.add_argument("file")
    g = f.add_mutually_exclusive_group(required=True)
    g.add_argument("--node", type=int, nargs="+")
    g.add_argument("--all", action="store_true")
    f.add_argument("--force", action="store_true", help="nahrát i stejnou verzi")
    f.add_argument("--yes", action="store_true", help="neptat se, jestli stroj stojí")
    f.set_defaults(f=cmd_flash)
    args = p.parse_args()
    kw = {"bitrate": args.bitrate} if args.bitrate else {}
    with can.Bus(interface=args.interface, channel=args.channel, **kw) as bus:
        try:
            args.f(bus, args)
        except (UpdateError, can.CanError) as e:
            sys.exit(f"Chyba: {e}")


if __name__ == "__main__":
    main()
