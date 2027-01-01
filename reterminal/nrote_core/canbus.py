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
# CiA 305 tabulka 0: rychlost → index pro LSS 0x13
LSS_BITRATE = {1000000: 0, 800000: 1, 500000: 2, 250000: 3, 125000: 4, 50000: 6, 20000: 7, 10000: 8}

NMT_STATES = {0x00: "boot", 0x04: "stopped", 0x05: "operational", 0x7F: "pre-operational"}
EMCY_TEXT = {0x8120: "CAN pasivní", 0x8140: "návrat z bus-off", 0x8130: "ztráta heartbeat reTerminalu",
             0x3100: "podpětí", 0x2300: "přetížení výstupu lampy", 0x5000: "chyba dotykového čipu",
             0x6100: "chyba konfigurace", 0x0000: "bez chyby"}
MASTER_ID = 1
LSS_TX, LSS_RX = 0x7E5, 0x7E4
VENDOR = 0x4E524F54                     # „NROT“
PRODUCTS = {1: "light", 2: "button", 3: "touch"}
TYPE_RANGE = {"light": [(20, 39), (10, 19)], "button": [(40, 59)], "touch": [(60, 79)]}
ANIM = {"off": 0, "on": 1, "breathe": 2, "blink": 3, "chase": 4, "alternate": 5}


class CanMaster:
    def __init__(self, cfg, tags, on_input=None, interface="socketcan", channel=None):
        self.cc = cfg["can"]
        self.tags = tags
        self.on_input = on_input   # fn(module, input_no 1..4, pressed: bool | None, edge: bool, held: bool)
        self.on_link = None        # fn(module, ok) – modul začal / přestal posílat data
        self.on_touch = None       # fn(module, stav dotyku) – gesta vyhodnocuje Logic
        self.interface = interface
        self.channel = channel or self.cc["interface"]
        self.mods = {m["node"]: dict(m) for m in self.cc["modules"]}
        self.state = {n: {"seen": 0.0, "nmt": None, "edges": None, "in": None, "fresh": False, "online": False} for n in self.mods}
        self.scene = {}        # node -> (scene, brightness, flags)
        self.lamps = {}        # node -> [m1..m4]
        self.sent_at = {}
        self.sdo_wait: dict[int, asyncio.Future] = {}
        self.sdo_key = b""
        self.lss_wait: asyncio.Future | None = None
        self.lss_lock = asyncio.Lock()
        self.sdo_lock = asyncio.Lock()
        self.bus = None
        self.tx_error = False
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
        value = int(value) & ((1 << (8 * size)) - 1)
        data = struct.pack("<BHB", cs, index, sub) + value.to_bytes(4, "little")
        resp = await self._sdo(node, data, timeout)
        if resp[0] == 0x80:
            return struct.unpack_from("<I", resp, 4)[0]
        return None

    async def sdo_read(self, node, index, sub, timeout=0.5):
        """SDO expedited upload. Vrací číslo (bez znaménka)."""
        resp = await self._sdo(node, struct.pack("<BHB", 0x40, index, sub) + bytes(4), timeout)
        if resp[0] == 0x80:
            raise RuntimeError(f"SDO 0x{index:04X}:{sub} uzel {node}: přerušeno 0x{struct.unpack_from('<I', resp, 4)[0]:08X}")
        n = 4 - ((resp[0] >> 2) & 3) if resp[0] & 0x01 else 4
        return int.from_bytes(resp[4:4 + n], "little")

    async def _sdo(self, node, data, timeout):
        async with self.sdo_lock:
            fut = asyncio.get_running_loop().create_future()
            self.sdo_wait[node] = fut
            self.sdo_key = bytes(data[1:4])
            self._send(0x600 + node, data)
            try:
                return await asyncio.wait_for(fut, timeout)
            finally:
                self.sdo_wait.pop(node, None)

    # ------------------------------------------------------------------ uvádění do provozu (LSS, CiA 305)
    async def _lss(self, data, timeout=0.1):
        """Pošle LSS požadavek; vrací odpověď nebo None (u fastscanu = „nikdo“)."""
        self.lss_wait = asyncio.get_running_loop().create_future()
        self._send(LSS_TX, bytes(data).ljust(8, b"\0"))
        try:
            return await asyncio.wait_for(self.lss_wait, timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self.lss_wait = None

    async def lss_fastscan(self):
        """Najde jeden modul bez adresy. Vrací identitu [vendor, product, revision, serial] nebo None.
        Nalezený modul zůstane v konfiguračním stavu LSS."""
        if await self._lss(struct.pack("<BIBBB", 0x51, 0, 0x80, 0, 0)) is None:
            return None
        ident = [0, 0, 0, 0]
        for sub in range(4):
            for bit in range(31, -1, -1):
                if await self._lss(struct.pack("<BIBBB", 0x51, ident[sub], bit, sub, sub)) is None:
                    ident[sub] |= 1 << bit
            if await self._lss(struct.pack("<BIBBB", 0x51, ident[sub], 0, sub, (sub + 1) % 4)) is None:
                raise RuntimeError("fastscan: modul přestal odpovídat")
        return ident

    async def lss_select(self, ident):
        """Switch state selective podle identity (vendor, product, revision, serial)."""
        for cs, v in zip((0x40, 0x41, 0x42), ident[:3]):
            self._send(LSS_TX, struct.pack("<BI", cs, v).ljust(8, b"\0"))
            await asyncio.sleep(0.005)
        r = await self._lss(struct.pack("<BI", 0x43, ident[3]), 0.3)
        if not r or r[0] != 0x44:
            raise RuntimeError("LSS: modul s touto identitou neodpověděl")

    async def lss_set_node(self, node):
        r = await self._lss(bytes([0x11, node]), 0.3)
        if not r or r[0] != 0x11 or r[1] != 0:
            raise RuntimeError(f"LSS: node-ID {node} nepřijato ({r and r[1]})")
        # Vždy i bit timing (CiA 305 tabulka 0) před uložením: FW modulů do 576d019 jinak uložil 1 Mbit/s
        # a po restartu se ze sběrnice ztratil.
        idx = LSS_BITRATE.get(int(self.cc.get("bitrate", 500000)))
        if idx is None:
            raise RuntimeError(f"LSS: rychlost {self.cc.get('bitrate')} není v tabulce CiA 305")
        r = await self._lss(bytes([0x13, 0, idx]), 0.3)
        if not r or r[0] != 0x13 or r[1] != 0:
            raise RuntimeError(f"LSS: nastavení rychlosti nepřijato ({r and r[1]})")
        r = await self._lss(bytes([0x17]), 1.0)
        if not r or r[0] != 0x17 or r[1] != 0:
            raise RuntimeError("LSS: uložení node-ID selhalo")
        self._send(LSS_TX, bytes([0x04, 0x00]).ljust(8, b"\0"))     # switch global → waiting, nové ID platí

    async def read_identity(self, node):
        return [await self.sdo_read(node, 0x1018, i) for i in range(1, 5)]

    def free_node(self, typ, taken):
        """Node-ID pro nový modul daného typu: role z machine.yaml, která není online, jinak volné ID v rozsahu."""
        for n, m in self.mods.items():
            if m["type"] == typ and not self.state[n]["online"] and n not in taken:
                return n
        for lo, hi in TYPE_RANGE[typ]:
            for n in range(lo, hi + 1):
                if n not in self.mods and n not in taken:
                    return n
        raise RuntimeError(f"pro typ {typ} není volné node-ID")

    async def commission_new(self, progress=None):
        """Přidělí adresy všem modulům bez adresy (fastscan → node-ID podle typu → uložit)."""
        async with self.lss_lock:
            done, taken = [], {n for n, st in self.state.items() if st["online"]}
            taken |= {int(k.split(".")[2]) for k in self.tags.values if k.startswith("can.unknown.")}
            for _ in range(32):
                for attempt in range(3):           # zpožděná odpověď (zatížená sběrnice) → fastscan znovu od začátku
                    try:
                        ident = await self.lss_fastscan()
                        break
                    except RuntimeError:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(0.3)
                if ident is None:
                    break
                typ = PRODUCTS.get(ident[1])
                if ident[0] != VENDOR or not typ:
                    self._send(LSS_TX, bytes([0x04, 0x00]).ljust(8, b"\0"))
                    raise RuntimeError(f"neznámý modul (vendor 0x{ident[0]:08X}, product {ident[1]})")
                node = self.free_node(typ, taken)
                await self.lss_set_node(node)
                taken.add(node)
                item = {"node": node, "type": typ, "role": self.mods.get(node, {}).get("role"),
                        "serial": f"{ident[3]:08X}", "revision": f"{ident[2] >> 16}.{ident[2] & 0xFFFF}"}
                done.append(item)
                if progress:
                    progress(item)
                await asyncio.sleep(0.05)
            return done

    async def readdress(self, old, new):
        """Změní node-ID modulu (např. vyměněný modul do role z machine.yaml)."""
        async with self.lss_lock:
            ident = await self.read_identity(old)
            await self.lss_select(ident)
            await self.lss_set_node(new)
            return {"node": new, "serial": f"{ident[3]:08X}"}

    async def identify(self, node, seconds=10):
        """Modul bliká (světlo / kontrolky), aby ho technik našel ve stroji."""
        return await self.sdo_write(node, 0x2F00, 0, seconds, 2)

    async def configure(self, node, cfg):
        """Nahraje konfiguraci modulu a definice scén z machine.yaml a uloží je do flash modulu."""
        m = self.mods[node]
        writes = []
        if m["type"] in ("light", "touch"):
            ob = m.get("object", {})
            # role světla: 0 maják, 1 pásek, 2 prstenec touch (light_role v machine.yaml, jinak podle počtu pixelů)
            role = 2 if m["type"] == "touch" else {"beacon": 0, "strip": 1}.get(
                m.get("light_role"), 1 if int(m.get("pixels", 0)) > 24 else 0)
            if m["type"] == "light":
                chip = str(m.get("chip", "")).upper()
                rgbw = 1 if ("RGBW" in chip or chip.startswith("WS2814") or chip.startswith("SK6812")) else 0
                order = int(str(m.get("color_order", "0x3012" if rgbw else "0x1023")), 0)
                writes += [(0x2000, 1, role, 1), (0x2000, 3, rgbw, 1), (0x2000, 4, order, 2)]
                if m.get("pixels"):
                    writes.append((0x2000, 2, int(m["pixels"]), 2))
                if role == 0:       # maják: počet svítících pixelů odshora (0 = všechny)
                    writes.append((0x2000, 7, int(m.get("lit_pixels", 0)), 1))
            writes += [(0x2000, 5, int(m.get("max_brightness", 255)), 1),
                       (0x2000, 6, int(cfg["lights"]["no_comm_scene"]), 1)]
            for n, sc in sorted(cfg["lights"].get("scenes", {}).items()):
                idx = 0x2100 + int(n)
                writes += [(idx, 1, sc["color"], 4), (idx, 2, sc.get("color2", 0), 4),
                           (idx, 3, sc["anim"], 1), (idx, 4, sc.get("period", 1000), 2),
                           (idx, 5, sc.get("param", 50), 1)]
            if m["type"] == "touch":
                for sub, key, size in ((1, "threshold", 2), (2, "steps", 1), (3, "highlight", 1), (4, "reverse", 1),
                                       (5, "led_at_12", 1), (6, "tpdo_ms", 2), (7, "tpdo_min_ms", 2), (8, "tap_ms", 2)):
                    if key in ob:
                        writes.append((0x2300, sub, int(ob[key]), size))
        elif m["type"] == "button":
            ob = m.get("object", {})
            for sub, key, size in ((1, "debounce_ms", 1), (2, "hold_ms", 2), (3, "lamp_max", 1), (4, "tpdo_ms", 2)):
                if key in ob:
                    writes.append((0x2200, sub, int(ob[key]), size))
        errors = []
        for idx, sub, val, size in writes:
            ab = await self.sdo_write(node, idx, sub, val, size)
            if ab:
                errors.append(f"0x{idx:04X}:{sub} → přerušeno 0x{ab:08X}")
        if not errors:
            ab = await self.sdo_write(node, 0x1010, 1, 0x65766173, 4)    # „save“
            if ab:
                errors.append(f"uložení 0x1010 → 0x{ab:08X}")
        self.sent_at[node] = 0
        return {"node": node, "writes": len(writes), "errors": errors}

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
                self._all_lost()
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
            if self.tx_error:
                self.tx_error = False
                self.tags.update({"can.error": ""})
        except can.CanError as e:
            self.tx_error = True
            self.tags.update({"can.error": f"odeslání 0x{cob:03X}: {e}"})

    async def _heartbeat(self):
        while True:
            self._send(0x700 + MASTER_ID, bytes([0x05]))
            await asyncio.sleep(self.cc["heartbeat_ms"] / 1000)

    async def _sync(self):
        while True:
            self._send(0x080, b"")
            await asyncio.sleep(self.cc["sync_ms"] / 1000)

    def _lost(self, n):
        """Modul neodpovídá nebo restartoval: zapomenout jeho stav, nic z doby výpadku neprovádět."""
        st = self.state[n]
        st["edges"] = st["in"] = None
        if st["fresh"] and self.on_link:
            self.on_link(self.mods[n], False)
        st["fresh"] = False

    def _all_lost(self):
        """Celá sběrnice je nedostupná (rozhraní zmizelo, chyba ovladače)."""
        for n, st in self.state.items():
            self._lost(n)
            st["seen"], st["online"], st["nmt"] = 0.0, False, None
            self.tags.update({f"can.{self.mods[n]['role']}.online": False})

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
                        self.sent_at[n] = 0
                    else:
                        self._lost(n)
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
        if cob == LSS_RX:
            if self.lss_wait and not self.lss_wait.done():
                self.lss_wait.set_result(d)
            return
        if fn == 0x580 and node in self.sdo_wait:
            f = self.sdo_wait[node]
            # jen odpověď na právě čekající objekt; opožděná odpověď na předchozí dotaz se zahodí
            if not f.done() and len(d) == 8 and d[1:4] == self.sdo_key:
                f.set_result(d)
            return
        if node not in self.mods:
            if fn == 0x700 and node != MASTER_ID:
                self.tags.update({f"can.unknown.{node}": time.time()})
            return
        m = self.mods[node]
        role, st = m["role"], self.state[node]
        if fn == 0x700 and d:
            st["seen"] = time.monotonic()
            nmt = NMT_STATES.get(d[0] & 0x7F, hex(d[0]))
            if d[0] == 0x00:            # boot-up: modul po restartu čeká na nové RPDO
                self._lost(node)
                self.sent_at[node] = 0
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
        elif fn == 0x180:
            now = time.monotonic()
            if st["fresh"] and now - st["seen"] >= self.cc["node_timeout_ms"] / 1000:
                self._lost(node)        # ozval se po výpadku dřív, než si toho všiml _watch
            st["seen"] = now
            if not st["fresh"]:
                st["fresh"] = True
                if self.on_link:
                    self.on_link(m, True)
            if m["type"] == "button" and len(d) >= 5:
                self._button(m, st, d)
            elif m["type"] == "touch" and len(d) >= 4:
                ang = d[0] | d[1] << 8
                t = {"angle": None if ang == 0xFFFF else ang, "ring": bool(d[2] & 1), "center": bool(d[2] & 2),
                     "blocked": bool(d[2] & 4), "fault": bool(d[2] & 8),
                     "steps": struct.unpack("b", d[3:4])[0], "taps": d[4] if len(d) >= 5 else 0}
                self.tags.update({f"can.{role}.{k}": v for k, v in t.items()})
                if self.on_touch:
                    self.on_touch(m, t)

    def _button(self, m, st, d):
        role = m["role"]
        inputs = [bool(d[0] >> i & 1) for i in range(4)]
        held = [bool(d[5] >> i & 1) for i in range(4)] if len(d) >= 6 else [False] * 4
        edges = list(d[1:5])
        prev_in = st["in"]           # None = první data po startu / výpadku: předat i výchozí stav
        self.tags.update({f"can.{role}.in": inputs, f"can.{role}.held": held})
        if st["edges"] is not None and self.on_input:
            for i in range(4):
                k = (edges[i] - st["edges"][i]) & 0xFF
                if 0 < k < 10:
                    self.on_input(m, i + 1, True, True, held[i])
        if self.on_input:
            for i in range(4):
                if prev_in is None or prev_in[i] != inputs[i]:
                    self.on_input(m, i + 1, inputs[i], False, held[i])
        st["edges"], st["in"] = edges, inputs


# ====================================================================== simulované moduly

class SimModules:
    """Simulace CAN modulů na virtuální sběrnici python-can (vývoj a testy bez HW).

    Moduly z machine.yaml startují nakonfigurované. Ze stránky /sim lze za běhu přidávat a odebírat
    další moduly – s adresou nebo bez ní (pak čekají na přidělení přes LSS) – mačkat tlačítka,
    dotýkat se prstence a sledovat, co moduly svítí."""

    def __init__(self, cfg, channel="nrote-sim", spare=("light",), on_change=None):
        self.cfg = cfg
        self.channel = channel
        self.devs: list[dict] = []
        self.on_change = on_change
        self.cfg_nodes = {m["node"] for m in cfg["can"]["modules"]}
        self._uid = 0
        self._serial = 0x1000
        for m in cfg["can"]["modules"]:
            self.add(m["type"], m["node"], {k: m.get(k) for k in ("role", "name", "light_role", "tiers", "segments",
                                                                 "pixels", "lit_tiers", "inputs", "lamps", "box", "gestures", "led")
                                             if m.get(k) is not None})
        for t in spare:
            self.add(t, None, {"name": "náhradní modul"})
        self.master_seen = 0.0
        self.bus = None

    # --- správa modulů
    @property
    def mods(self):
        return {d["node"]: d for d in self.devs if d["node"] is not None}

    @property
    def unconf(self):
        return [d for d in self.devs if d["node"] is None]

    @property
    def scene(self):
        return {d["node"]: d["scene"] for d in self.devs if d["node"] is not None and d["scene"] is not None}

    @property
    def lamps(self):
        return {d["node"]: d["lamps"] for d in self.devs if d["node"] is not None and d["lamps"] is not None}

    def add(self, typ, node=None, params=None):
        if typ not in PRODUCTS.values():
            raise ValueError(f"neznámý typ modulu {typ}")
        if node is not None and node in self.mods:
            raise ValueError(f"uzel {node} už na sběrnici je")
        self._uid += 1
        self._serial += 1
        p = dict(params or {})
        if typ == "light":
            role = p.get("light_role") or "strip"
            p["light_role"] = role
            if role == "beacon":
                p.setdefault("tiers", 9)
                p.setdefault("lit_tiers", (int(p["tiers"]) + 1) // 2)
            else:
                p.setdefault("segments", int(p.get("pixels") or 20))
        prod = {v: k for k, v in PRODUCTS.items()}[typ]
        d = {"uid": self._uid, "type": typ, "node": node, "ident": [VENDOR, prod, 0x00010000, self._serial],
             "params": p, "inputs": 0, "edges": [0, 0, 0, 0], "held": 0, "od": {}, "lss": None, "pos": 0,
             "new": None, "boot": True, "identify": 0, "identify_t": 0.0, "scene": None, "bright": 255,
             "lamps": None, "touch": {"angle": None, "ring": False, "center": False, "steps": 0, "taps": 0},
             "online": True}
        self.devs.append(d)
        self._changed()
        return d

    def remove(self, uid):
        self.devs = [d for d in self.devs if d["uid"] != uid]
        self._changed()

    def set_online(self, uid, on):
        for d in self.devs:
            if d["uid"] == uid:
                d["online"] = bool(on)
                d["boot"] = bool(on)
        self._changed()

    def by_uid(self, uid):
        return next(d for d in self.devs if d["uid"] == uid)

    def snapshot(self):
        out = []
        for d in self.devs:
            looks = {}
            for (idx, sub), v in d["od"].items():
                if 0x2100 <= idx <= 0x210F:
                    looks.setdefault(idx - 0x2100, {})[sub] = v
            out.append({"uid": d["uid"], "type": d["type"], "node": d["node"], "params": d["params"],
                        "serial": f"{d['ident'][3]:08X}", "lss": d["lss"], "online": d["online"],
                        "scene": d["scene"], "bright": d["bright"], "lamps": d["lamps"], "inputs": d["inputs"],
                        "touch": d["touch"], "looks": looks,
                        "identify": round(max(0.0, d["identify_t"] - time.monotonic())),
                        "pixels": d["od"].get((0x2000, 2)), "lost": d["od"].get((0x2000, 6)),
                        "lit": d["od"].get((0x2000, 7)),
                        "known": d["node"] in self.cfg_nodes,
                        "master": time.monotonic() - self.master_seen < 0.75})
        return out

    def _changed(self):
        if self.on_change:
            self.on_change()

    def _tx(self, cob, data):
        if self.bus:
            self.bus.send(can.Message(arbitration_id=cob, data=bytes(data), is_extended_id=False))

    async def run(self):
        self.bus = can.Bus(interface="virtual", channel=self.channel, receive_own_messages=False)
        reader = can.AsyncBufferedReader()
        can.Notifier(self.bus, [reader], loop=asyncio.get_running_loop())
        asyncio.create_task(self._cyclic())
        async for msg in reader:
            self._rx(msg.arbitration_id, bytes(msg.data))

    def _live(self):
        return [d for d in self.devs if d["online"]]

    def _rx(self, cob, d):
        node = cob & 0x7F
        if cob == 0x701:
            self.master_seen = time.monotonic()
            return
        if cob == LSS_TX:
            self._lss(d)
            return
        dev = next((x for x in self._live() if x["node"] == node), None) if node else None
        if not dev:
            return
        if cob & 0x780 == 0x200:
            if dev["type"] == "button":
                dev["lamps"] = list(d[:4])
            else:
                if dev["scene"] != d[0] or dev["bright"] != d[1]:
                    dev["scene"], dev["bright"] = d[0], d[1]
                    self._changed()
        elif cob & 0x780 == 0x600:
            cs, idx, sub = d[0], d[1] | d[2] << 8, d[3]
            if cs == 0x40:
                v = dev["ident"][sub - 1] if idx == 0x1018 and 1 <= sub <= 4 else dev["od"].get((idx, sub))
                if v is None:
                    self._tx(0x580 + node, bytes([0x80]) + d[1:4] + struct.pack("<I", 0x06020000))
                else:
                    self._tx(0x580 + node, bytes([0x43]) + d[1:4] + struct.pack("<I", v & 0xFFFFFFFF))
            else:
                n = 4 - ((cs >> 2) & 3)
                dev["od"][(idx, sub)] = int.from_bytes(d[4:4 + n], "little")
                if idx == 0x2F00:
                    dev["identify"] = dev["od"][(idx, sub)]
                    dev["identify_t"] = time.monotonic() + dev["identify"]
                self._tx(0x580 + node, bytes([0x60]) + d[1:4] + bytes(4))
                self._changed()

    def _lss(self, d):
        cs = d[0]
        allm = self._live()
        if cs == 0x04:                                   # switch global
            for m in allm:
                m["lss"] = "config" if d[1] == 1 else None
                if d[1] == 0 and m.get("new"):
                    m["node"], m["new"], m["boot"] = m["new"], None, True
                    self._changed()
        elif cs == 0x51:                                 # fastscan – odpovídá jen modul bez adresy
            idn, bit, sub, nxt = struct.unpack_from("<IBBB", d, 1)
            for m in allm:
                if m["node"] is not None:
                    continue
                if bit == 0x80:
                    m["lss"], m["pos"] = "scan", 0
                    self._tx(LSS_RX, bytes([0x4F]).ljust(8, b"\0"))
                elif m["lss"] == "scan" and sub == m["pos"]:
                    mask = (0xFFFFFFFF << bit) & 0xFFFFFFFF
                    if (m["ident"][sub] ^ idn) & mask == 0:
                        self._tx(LSS_RX, bytes([0x4F]).ljust(8, b"\0"))
                        if bit == 0:
                            if nxt < sub:
                                m["lss"] = "config"
                            m["pos"] = nxt
        elif 0x40 <= cs <= 0x43:                         # switch selective
            v = struct.unpack_from("<I", d, 1)[0]
            for m in allm:
                if cs == 0x40:
                    m["sel"] = 0
                if m.get("sel", -1) == cs - 0x40 and m["ident"][cs - 0x40] == v:
                    m["sel"] = cs - 0x40 + 1
                    if cs == 0x43:
                        m["lss"] = "config"
                        self._tx(LSS_RX, bytes([0x44]).ljust(8, b"\0"))
        else:
            for m in allm:
                if m["lss"] != "config":
                    continue
                if cs == 0x11:
                    m["new"] = d[1]
                    self._tx(LSS_RX, bytes([0x11, 0]).ljust(8, b"\0"))
                elif cs == 0x13:
                    m["bt"] = (d[1], d[2])
                    self._tx(LSS_RX, bytes([0x13, 0 if d[1] == 0 and d[2] == 2 else 1]).ljust(8, b"\0"))
                elif cs == 0x17:
                    # jako starý FW: bez předchozího 0x13 by se uložil 1 Mbit/s → simulace to odmítne
                    ok = m.get("bt") == (0, 2)
                    self._tx(LSS_RX, bytes([0x17, 0 if ok else 2]).ljust(8, b"\0"))

    # --- vstupy
    def press(self, node, inp, down=True, uid=None):
        m = self.by_uid(uid) if uid else self.mods[node]
        bit = 1 << (inp - 1)
        if down and not m["inputs"] & bit:
            m["edges"][inp - 1] = (m["edges"][inp - 1] + 1) & 0xFF
        m["inputs"] = m["inputs"] | bit if down else m["inputs"] & ~bit
        if m["node"] is not None and m["online"]:
            self._pdo(m)
        self._changed()

    def touch(self, uid, angle=None, center=False):
        m = self.by_uid(uid)
        t = m["touch"]
        old = t["angle"]
        if angle is not None and old is not None:
            delta = ((angle - old + 180) % 360) - 180
            steps_per_rev = int(m["od"].get((0x2300, 2), 24))
            t["acc"] = t.get("acc", 0.0) + delta * steps_per_rev / 360
            k = int(t["acc"])
            t["acc"] -= k
            t["steps"] = (t["steps"] + k + 128) % 256 - 128
        if center and not t["center"]:
            t["taps"] = (t["taps"] + 1) & 0xFF
        t["angle"], t["ring"], t["center"] = (None if angle is None else int(angle) % 360), angle is not None, bool(center)
        if m["node"] is not None and m["online"]:
            self._pdo(m)
        self._changed()

    def _pdo(self, m):
        n = m["node"]
        if m["type"] == "button":
            self._tx(0x180 + n, bytes([m["inputs"], *m["edges"], 0]))
        elif m["type"] == "touch":
            t = m["touch"]
            ang = 0xFFFF if t["angle"] is None else t["angle"]
            fl = (1 if t["ring"] else 0) | (2 if t["center"] else 0)
            self._tx(0x180 + n, struct.pack("<HBbB", ang, fl, t["steps"], t["taps"]))

    async def _cyclic(self):
        while True:
            for m in self._live():
                if m["node"] is None:
                    continue
                self._tx(0x700 + m["node"], b"\x00" if m["boot"] else b"\x05")
                if m["boot"]:
                    m["boot"] = False
                    m["scene"], m["lamps"] = None, None
                if m["type"] in ("button", "touch"):
                    self._pdo(m)
            await asyncio.sleep(0.1)
