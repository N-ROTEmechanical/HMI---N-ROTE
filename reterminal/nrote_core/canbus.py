"""CANopen master pro moduly N-ROTE na sběrnici reTerminalu (SocketCAN can0).

Minimální rozsah podle docs/can-protocol.md: NMT, heartbeat, SYNC, PDO, EMCY, SDO expedited.
reTerminal je uzel 1.
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time

import can

log = logging.getLogger("nrote.can")

NMT_STATES = {0x00: "boot", 0x04: "stopped", 0x05: "operational", 0x7F: "pre-operational"}
EMCY_TEXT = {0x8120: "CAN pasivní", 0x8140: "návrat z bus-off", 0x8130: "ztráta heartbeat reTerminalu",
             0x3100: "podpětí", 0x2300: "přetížení výstupu lampy", 0x5000: "chyba dotykového čipu",
             0x6100: "chyba konfigurace", 0x0000: "bez chyby"}
MASTER_ID = 1


class CanMaster:
    def __init__(self, cfg, tags, on_input=None, interface="socketcan", channel=None):
        self.cc = cfg["can"]
        self.tags = tags
        self.on_input = on_input   # fn(module, input_no 1..4, pressed: bool | None, edge: bool, held: bool)
        self.interface = interface
        self.channel = channel or self.cc["interface"]
        self.mods = {m["node"]: dict(m) for m in self.cc["modules"]}
        self.state = {n: {"seen": 0.0, "nmt": None, "edges": None, "online": False} for n in self.mods}
        self.scene = {}        # node -> (scene, brightness, flags)
        self.lamps = {}        # node -> [m1..m4]
        self.sent_at = {}
        self.sdo_wait: dict[int, asyncio.Future] = {}
        self.bus = None
        self._stop = False
        self.tags.update({"can.connected": False, "can.error": ""})
        for m in self.mods.values():
            self.tags.update({f"can.{m['role']}.online": False})

    # ------------------------------------------------------------------ API
    def set_scene(self, node, scene, brightness=255, flags=0):
        v = (int(scene) & 0xFF, int(brightness) & 0xFF, int(flags) & 0xFF)
        if self.scene.get(node) != v:
            self.scene[node] = v
            self._send(0x200 + node, bytes([*v, 0]))
            self.sent_at[node] = time.monotonic()

    def set_lamps(self, node, modes):
        v = [int(x) & 0xFF for x in (list(modes) + [0, 0, 0, 0])[:4]]
        if self.lamps.get(node) != v:
            self.lamps[node] = v
            self._send(0x200 + node, bytes(v))
            self.sent_at[node] = time.monotonic()

    async def sdo_write(self, node, index, sub, value, size=4, timeout=0.5):
        """SDO expedited download. Vrací None (OK) nebo kód přerušení."""
        cs = {1: 0x2F, 2: 0x2B, 3: 0x27, 4: 0x23}[size]
        data = struct.pack("<BHB", cs, index, sub) + int(value).to_bytes(4, "little", signed=value < 0)
        fut = asyncio.get_running_loop().create_future()
        self.sdo_wait[node] = fut
        self._send(0x600 + node, data)
        try:
            resp = await asyncio.wait_for(fut, timeout)
        finally:
            self.sdo_wait.pop(node, None)
        if resp[0] == 0x80:
            return struct.unpack_from("<I", resp, 4)[0]
        return None

    def nmt(self, cmd, node=0):
        self._send(0x000, bytes([cmd, node]))

    # ------------------------------------------------------------------ běh
    async def run(self):
        while not self._stop:
            try:
                self.bus = can.Bus(interface=self.interface, channel=self.channel,
                                   receive_own_messages=False)
                self.tags.update({"can.connected": True, "can.error": ""})
                log.info("CAN %s/%s otevřen", self.interface, self.channel)
                reader = can.AsyncBufferedReader()
                notifier = can.Notifier(self.bus, [reader], loop=asyncio.get_running_loop())
                tasks = [asyncio.create_task(self._heartbeat()), asyncio.create_task(self._sync()),
                         asyncio.create_task(self._watch())]
                self.nmt(0x01)   # Start all
                try:
                    async for msg in reader:
                        self._rx(msg)
                        if self._stop:
                            break
                finally:
                    for t in tasks:
                        t.cancel()
                    notifier.stop()
            except Exception as e:  # noqa: BLE001
                msg = str(e) or e.__class__.__name__
                if self.tags.get("can.error") != msg:
                    log.warning("CAN %s: %s", self.channel, msg)
                self.tags.update({"can.connected": False, "can.error": msg})
            finally:
                if self.bus:
                    try:
                        self.bus.shutdown()
                    except Exception:  # noqa: BLE001
                        pass
                    self.bus = None
            await asyncio.sleep(2)

    def stop(self):
        self._stop = True

    def _send(self, cob, data):
        if not self.bus:
            return
        try:
            self.bus.send(can.Message(arbitration_id=cob, data=data, is_extended_id=False))
        except can.CanError as e:
            self.tags.update({"can.error": f"odeslání 0x{cob:03X}: {e}"})

    async def _heartbeat(self):
        while True:
            self._send(0x700 + MASTER_ID, bytes([0x05]))
            await asyncio.sleep(self.cc["heartbeat_ms"] / 1000)

    async def _sync(self):
        while True:
            self._send(0x080, b"")
            await asyncio.sleep(self.cc["sync_ms"] / 1000)

    async def _watch(self):
        """Hlídání heartbeat modulů a periodické obnovení RPDO (modul po restartu dostane stav)."""
        while True:
            now = time.monotonic()
            for n, st in self.state.items():
                online = now - st["seen"] < self.cc["node_timeout_ms"] / 1000
                if online != st["online"]:
                    st["online"] = online
                    role = self.mods[n]["role"]
                    self.tags.update({f"can.{role}.online": online})
                    if online:
                        log.info("modul %s (uzel %d) online", role, n)
                        st["edges"] = None
                        self.sent_at[n] = 0
                    else:
                        log.warning("modul %s (uzel %d) neodpovídá", role, n)
                if now - self.sent_at.get(n, 0) > 1.0:
                    self.sent_at[n] = now
                    if n in self.scene:
                        self._send(0x200 + n, bytes([*self.scene[n], 0]))
                    elif n in self.lamps:
                        self._send(0x200 + n, bytes(self.lamps[n]))
            await asyncio.sleep(0.1)

    # ------------------------------------------------------------------ příjem
    def _rx(self, msg: can.Message):
        if msg.is_extended_id or msg.is_error_frame:
            return
        cob, d = msg.arbitration_id, bytes(msg.data)
        fn, node = cob & 0x780, cob & 0x7F
        if node not in self.mods:
            if fn == 0x700 and node != MASTER_ID:
                self.tags.update({f"can.unknown.{node}": time.time()})
            return
        m = self.mods[node]
        role, st = m["role"], self.state[node]
        if fn == 0x700 and d:
            st["seen"] = time.monotonic()
            nmt = NMT_STATES.get(d[0] & 0x7F, hex(d[0]))
            if nmt != st["nmt"]:
                st["nmt"] = nmt
                self.tags.update({f"can.{role}.nmt": nmt})
                if nmt == "pre-operational":
                    self.nmt(0x01, node)
                    self.sent_at[node] = 0
        elif fn == 0x080 and len(d) >= 3:
            code = d[0] | d[1] << 8
            self.tags.update({f"can.{role}.emcy": {"code": f"0x{code:04X}", "text": EMCY_TEXT.get(code, ""),
                                                   "t": time.time()}})
        elif fn == 0x580 and node in self.sdo_wait:
            f = self.sdo_wait[node]
            if not f.done():
                f.set_result(d)
        elif fn == 0x180:
            if m["type"] == "button" and len(d) >= 5:
                self._button(m, st, d)
            elif m["type"] == "touch" and len(d) >= 4:
                ang = d[0] | d[1] << 8
                self.tags.update({f"can.{role}.angle": None if ang == 0xFFFF else ang,
                                  f"can.{role}.ring": bool(d[2] & 1), f"can.{role}.center": bool(d[2] & 2),
                                  f"can.{role}.blocked": bool(d[2] & 4), f"can.{role}.fault": bool(d[2] & 8),
                                  f"can.{role}.steps": struct.unpack("b", d[3:4])[0]})

    def _button(self, m, st, d):
        role = m["role"]
        inputs = [bool(d[0] >> i & 1) for i in range(4)]
        held = [bool(d[5] >> i & 1) for i in range(4)] if len(d) >= 6 else [False] * 4
        edges = list(d[1:5])
        prev_in = self.tags.get(f"can.{role}.in")
        self.tags.update({f"can.{role}.in": inputs, f"can.{role}.held": held})
        if st["edges"] is not None and self.on_input:
            for i in range(4):
                k = (edges[i] - st["edges"][i]) & 0xFF
                if 0 < k < 10:
                    self.on_input(m, i + 1, True, True, held[i])
        if prev_in is not None and self.on_input:
            for i in range(4):
                if prev_in[i] != inputs[i]:
                    self.on_input(m, i + 1, inputs[i], False, held[i])
        st["edges"] = edges


# ====================================================================== simulované moduly

class SimModules:
    """Simulace CAN modulů na virtuální sběrnici python-can (pro vývoj a testy bez HW)."""

    def __init__(self, cfg, channel="nrote-sim"):
        self.cfg = cfg
        self.channel = channel
        self.mods = {m["node"]: m for m in cfg["can"]["modules"]}
        self.scene = {}
        self.lamps = {}
        self.inputs = {n: 0 for n, m in self.mods.items() if m["type"] == "button"}
        self.edges = {n: [0, 0, 0, 0] for n in self.inputs}
        self.master_seen = 0.0
        self.bus = None

    async def run(self):
        self.bus = can.Bus(interface="virtual", channel=self.channel, receive_own_messages=False)
        reader = can.AsyncBufferedReader()
        can.Notifier(self.bus, [reader], loop=asyncio.get_running_loop())
        asyncio.create_task(self._tx())
        async for msg in reader:
            cob, d = msg.arbitration_id, bytes(msg.data)
            node = cob & 0x7F
            if cob == 0x701:
                self.master_seen = time.monotonic()
            elif cob & 0x780 == 0x200 and node in self.mods:
                if self.mods[node]["type"] == "button":
                    self.lamps[node] = list(d[:4])
                else:
                    self.scene[node] = d[0]
            elif cob & 0x780 == 0x600 and node in self.mods:
                self.bus.send(can.Message(arbitration_id=0x580 + node, data=bytes([0x60]) + d[1:4] + bytes(4),
                                          is_extended_id=False))

    def press(self, node, inp, down=True):
        bit = 1 << (inp - 1)
        if down and not self.inputs[node] & bit:
            self.edges[node][inp - 1] = (self.edges[node][inp - 1] + 1) & 0xFF
        self.inputs[node] = self.inputs[node] | bit if down else self.inputs[node] & ~bit
        self._pdo(node)

    def _pdo(self, node):
        self.bus.send(can.Message(arbitration_id=0x180 + node,
                                  data=bytes([self.inputs[node], *self.edges[node], 0]), is_extended_id=False))

    async def _tx(self):
        while True:
            for n, m in self.mods.items():
                self.bus.send(can.Message(arbitration_id=0x700 + n, data=b"\x05", is_extended_id=False))
                if m["type"] == "button":
                    self._pdo(n)
                elif m["type"] == "touch":
                    self.bus.send(can.Message(arbitration_id=0x180 + n, data=b"\xff\xff\x00\x00",
                                              is_extended_id=False))
            await asyncio.sleep(0.1)
