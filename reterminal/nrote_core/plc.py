"""Adaptér PLC Siemens S7 (PUT/GET, knihovna python-snap7) a simulované PLC.

Čte oblast Header+Plc z DB NR_HMI, zapisuje oblast Hmi. Příkazy jdou frontou s potvrzením
(HMI nastaví CmdCode/CmdArg a změní CmdSeq, PLC vrátí CmdAckSeq).
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import deque

from . import config as C
from .dblayout import IF_VERSION, build

log = logging.getLogger("nrote.plc")
CMD_MAX_AGE = 0.5   # s – příkaz, který tak dlouho čeká na odeslání, se zahodí (obsluha ho stiskne znovu)
CHUNK = 200  # bajtů na jeden požadavek (PDU S7-1200 = 240 B)


def real(v, nd=3):
    """Zaokrouhlené reálné číslo z PLC; NaN a nekonečno (vadné čidlo, dělení nulou) → None."""
    return round(v, nd) if math.isfinite(v) else None


class PlcAdapter:
    def __init__(self, cfg, tags, port=None, host=None):
        self.cfg = cfg
        self.tags = tags
        self.pc = cfg["plc"]
        self.act_udt, self.udt, self.lay = build(cfg)
        self.host = host or self.pc["ip"]
        self.port = port or self.pc.get("port", 102)
        self.client = None
        self.ra = (0, self.lay.range_of("Plc")[1])   # Header + Plc
        self.wa = self.lay.range_of("Hmi")
        self.hmi = bytearray(self.wa[1] - self.wa[0])
        self.life = 0
        self.seq = 0
        self.rseq = 0
        self.cmdq: deque = deque()
        self.pending = None          # (code, arg, seq, t0, future)
        self.manual = (0, 0, 0.0, 0.0, 0.0)  # index, cmd, speed, cíl, platnost do
        self.last_plc_life = None
        self.last_life_change = 0.0
        self.alarm_by_idx = {a["index"]: a["code"] for a in cfg["alarms"]}
        self.warn_by_idx = {a["index"]: a["code"] for a in cfg["warnings"]}
        self._stop = False
        self.tags.update({"plc.connected": False, "plc.alive": False, "plc.error": "",
                          "plc.target": f"{self.host}:{self.port} DB{self.pc['db']}"})

    # ---------------------------------------------------------------- API pro logiku
    def command(self, name: str, arg: int = 0) -> asyncio.Future:
        """Zařadí příkaz (start, stop, ack, ...).

        STOP a TSTOP předbíhají frontu a zruší čekající příkazy, aby se po nich už nic nerozběhlo."""
        fut = asyncio.get_event_loop().create_future()
        item = (C.COMMANDS[name], int(arg), fut, name, time.monotonic())
        if name in ("stop", "tstop"):
            keep = [i for i in self.cmdq if i[3] in ("stop", "tstop")]
            for i in self.cmdq:
                if i not in keep and not i[2].done():
                    i[2].set_result(("cancelled", None))
            self.cmdq = deque([item] + keep if name == "tstop" else keep + [item])
        else:
            if len(self.cmdq) > 20:
                fut.set_result(("dropped", None))
                return fut
            self.cmdq.append(item)
        return fut

    def set_user(self, uid: int, level: int):
        self._hset("Hmi.UserId", uid)
        self._hset("Hmi.UserLevel", level)

    def set_speed(self, pct: int):
        self._hset("Hmi.SpeedOverride", max(0, min(200, int(pct))))

    def set_input(self, idx: int, val: bool):
        if 0 <= idx < self.cfg["interface"]["inputs"]:
            self._hset(f"Hmi.Input[{idx}]", bool(val))

    def set_input_ok(self, idx: int, ok: bool):
        """Platnost vstupu. Neplatný vstup (modul neodpovídá) se zároveň vypne."""
        if 0 <= idx < self.cfg["interface"]["inputs"]:
            self._hset(f"Hmi.InputOk[{idx}]", bool(ok))
            if not ok:
                self._hset(f"Hmi.Input[{idx}]", False)

    def manual_cmd(self, index: int, cmd: int, speed: float = 0.0, target: float = 0.0, hold_ms: int = 400):
        """Ruční pohyb – platí jen hold_ms, grafika ho musí obnovovat (mrtvý muž)."""
        self.manual = (int(index), int(cmd), float(speed), float(target), time.monotonic() + hold_ms / 1000)

    def recipe(self, number: int, params: list) -> None:
        if not 1 <= int(number) <= 32767:
            raise ValueError("číslo receptury musí být 1 až 32767")
        if not params or not all(math.isfinite(float(p)) for p in params):
            raise ValueError("receptura nemá platné parametry")
        if not self.tags.get("plc.alive"):
            raise ValueError("recepturu nelze předat – PLC nekomunikuje")
        self._hset("Hmi.RecipeNumber", number)
        for i in range(self.cfg["interface"]["recipe_params"]):
            self._hset(f"Hmi.RecipeParam[{i}]", float(params[i]) if i < len(params) else 0.0)
        self.rseq = (self.rseq % 30000) + 1
        self._hset("Hmi.RecipeSeq", self.rseq)

    def _hset(self, path, v):
        self.lay.set(self.hmi, path, v, base=self.wa[0])

    # ---------------------------------------------------------------- smyčka
    async def run(self):
        fresh = asyncio.create_task(self._freshness())
        try:
            await self._run()
        finally:
            fresh.cancel()

    async def _freshness(self):
        """Hlídá stáří dat nezávisle na čtení: to může při výpadku sítě čekat i 5 s na odpověď."""
        while True:
            if self.tags.get("plc.alive") and not self._life_ok():
                log.warning("PLC %s: data jsou starší než %d ms", self.host, self.pc["life_timeout_ms"])
                self.tags.update({"plc.alive": False})
                self._fail_pending("offline")
            await asyncio.sleep(0.05)

    def _life_ok(self):
        return time.monotonic() - self.last_life_change < self.pc["life_timeout_ms"] / 1000

    async def _run(self):
        backoff = 1
        while not self._stop:
            try:
                await self._connect()
                backoff = 1
                await self._loop()
            except Exception as e:  # noqa: BLE001 – každá chyba = odpojení a nový pokus
                msg = str(e) or e.__class__.__name__
                if self.tags.get("plc.error") != msg:
                    log.warning("PLC %s: %s", self.host, msg)
                self.tags.update({"plc.connected": False, "plc.alive": False, "plc.error": msg})
                self._fail_pending("offline")
                await self._disconnect()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 5)

    def stop(self):
        self._stop = True

    async def _connect(self):
        import snap7
        self.client = snap7.Client()
        await asyncio.to_thread(self.client.connect, self.host, self.pc["rack"], self.pc["slot"], self.port)
        hdr = await self._read(0, self.lay.range_of("Header")[1])
        ver = self.lay.get(hdr, "Header.IfVersion")
        h = self.lay.get(hdr, "Header.LayoutHash")
        if ver != IF_VERSION or h != self.lay.hash:
            raise RuntimeError(
                f"Nesouhlasí rozhraní DB{self.pc['db']}: PLC IfVersion {ver} / LayoutHash {h}, "
                f"HMI očekává {IF_VERSION} / {self.lay.hash}. Importujte do TIA SCL vygenerované z machine.yaml.")
        # navázat na sekvence v PLC, aby se po restartu HMI neprovedl starý příkaz
        cur = await self._read(*self.wa)
        self.seq = self.lay.get(cur, "Hmi.CmdSeq", base=self.wa[0])
        self.rseq = self.lay.get(cur, "Hmi.RecipeSeq", base=self.wa[0])
        self._hset("Hmi.CmdSeq", self.seq)
        self._hset("Hmi.RecipeSeq", self.rseq)
        # po restartu HMI převzít i recepturu, jinak by se v PLC přepsala nulami
        mine = self.lay.get(self.hmi, "Hmi.RecipeNumber", base=self.wa[0])
        if mine == 0:
            for p in ["Hmi.RecipeNumber"] + [f"Hmi.RecipeParam[{i}]" for i in range(self.cfg["interface"]["recipe_params"])]:
                self._hset(p, self.lay.get(cur, p, base=self.wa[0]))
        self.last_life_change = time.monotonic()
        self.tags.update({"plc.connected": True, "plc.error": ""})
        log.info("PLC připojeno %s:%s DB%s (%d B)", self.host, self.port, self.pc["db"], self.lay.size)

    async def _disconnect(self):
        c, self.client = self.client, None
        if c:
            try:
                await asyncio.to_thread(c.disconnect)
            except Exception:  # noqa: BLE001
                pass

    async def _read(self, a, b):
        out = bytearray()
        while a < b:
            n = min(CHUNK, b - a)
            out += await asyncio.to_thread(self.client.db_read, self.pc["db"], a, n)
            a += n
        return out

    async def _write(self, a, data):
        o = 0
        while o < len(data):
            n = min(CHUNK, len(data) - o)
            await asyncio.to_thread(self.client.db_write, self.pc["db"], a + o, bytearray(data[o:o + n]))
            o += n

    async def _loop(self):
        period = self.pc["poll_ms"] / 1000
        while not self._stop:
            t0 = time.monotonic()
            buf = await self._read(*self.ra)
            self._decode(buf)
            self._commands(buf)
            self.life = (self.life + 1) % 30000
            self._hset("Hmi.HmiLife", self.life)
            idx, cmd, spd, tgt, until = self.manual
            if time.monotonic() > until:
                cmd = 0
            self._hset("Hmi.ManualIndex", idx)
            self._hset("Hmi.ManualCmd", cmd)
            self._hset("Hmi.ManualSpeed", spd)
            self._hset("Hmi.ManualTarget", tgt)
            await self._write(self.wa[0], self.hmi)
            await asyncio.sleep(max(0.0, period - (time.monotonic() - t0)))

    def _commands(self, buf):
        g = lambda p: self.lay.get(buf, p)  # noqa: E731
        now = time.monotonic()
        if not self.tags.get("plc.alive"):
            self._fail_pending("offline")      # nic neodkládat na dobu, až se PLC rozběhne
            return
        if self.pending and self.pending[5] not in ("stop", "tstop") and self.cmdq and self.cmdq[0][3] in ("stop", "tstop"):
            # STOP nečeká na potvrzení předchozího příkazu, přepíše ho
            if not self.pending[4].done():
                self.pending[4].set_result(("cancelled", None))
            self._clear_cmd()
        if self.pending:
            code, arg, seq, t0, fut, name = self.pending
            if g("Plc.CmdAckSeq") == seq:
                res = g("Plc.CmdResult")
                if not fut.done():
                    fut.set_result(("ok" if res >= 0 else "rejected", res))
                self.tags.update({"plc.lastCmd": f"{name}:{'ok' if res >= 0 else res}"})
                self._clear_cmd()
            elif now - t0 > 2.0:
                if not fut.done():
                    fut.set_result(("timeout", None))
                self.tags.update({"plc.lastCmd": f"{name}:timeout"})
                self._clear_cmd()
        while not self.pending and self.cmdq:
            code, arg, fut, name, t_in = self.cmdq.popleft()
            if now - t_in > CMD_MAX_AGE and name not in ("stop", "tstop"):   # opožděné zastavení je v pořádku
                if not fut.done():
                    fut.set_result(("expired", None))
                continue
            self.seq = (self.seq % 30000) + 1
            self._hset("Hmi.CmdCode", code)
            self._hset("Hmi.CmdArg", arg)
            self._hset("Hmi.CmdSeq", self.seq)
            self.pending = (code, arg, self.seq, now, fut, name)

    def _clear_cmd(self):
        """Vyřízený příkaz nenechávat v DB: druhá pojistka proti zopakování po restartu PLC."""
        self.pending = None
        self._hset("Hmi.CmdCode", 0)
        self._hset("Hmi.CmdArg", 0)

    def _fail_pending(self, why):
        futs = [it[2] for it in self.cmdq]
        self.cmdq.clear()
        if self.pending:
            futs.append(self.pending[4])
        self._clear_cmd()
        for fut in futs:
            if fut and not fut.done():
                fut.set_result((why, None))

    def _decode(self, buf):
        g = lambda p: self.lay.get(buf, p)  # noqa: E731
        now = time.monotonic()
        life = g("Header.PlcLife")
        if life != self.last_plc_life:
            self.last_plc_life = life
            self.last_life_change = now
        alive = self._life_ok()
        itf = self.cfg["interface"]
        st = g("Plc.State")
        t = {
            "plc.alive": alive,
            "plc.State": st,
            "plc.StateName": C.STATES.get(st, "unknown"),
            "plc.Mode": g("Plc.Mode"),
            "plc.Step": g("Plc.Step"),
            "plc.ActiveRecipe": g("Plc.ActiveRecipe"),
            "plc.GoodParts": g("Plc.GoodParts"),
            "plc.BadParts": g("Plc.BadParts"),
            "plc.CycleTime": real(g("Plc.CycleTime")),
            "plc.StopRequested": g("Plc.StopRequested"),
            "plc.TotalStop": g("Plc.TotalStop"),
            "plc.Homed": g("Plc.Homed"),
            "plc.alarms": [self.alarm_by_idx.get(i, f"A{i}") for i in range(itf["alarms"]) if g(f"Plc.Alarm[{i}]")],
            "plc.warnings": [self.warn_by_idx.get(i, f"W{i}") for i in range(itf["warnings"]) if g(f"Plc.Warning[{i}]")],
            "plc.Lamp": [g(f"Plc.Lamp[{i}]") for i in range(itf["lamps"])],
            "plc.recipeAck": g("Plc.RecipeAckSeq") == self.rseq,
        }
        for a in self.cfg["actuators"]:
            p = f"Plc.Actuator[{a['index']}]."
            t[f"plc.act.{a['id']}"] = {
                "status": g(p + "Status"), "pos": real(g(p + "Pos")), "speed": real(g(p + "Speed")),
                "ready": g(p + "Ready"), "error": g(p + "Error"), "manual": g(p + "Manual"),
                "sensors": [g(f"{p}Sensor[{i}]") for i in range(len(a["sensors"]))],
            }
        bad = [a["id"] for a in self.cfg["actuators"]
               if None in (t[f"plc.act.{a['id']}"]["pos"], t[f"plc.act.{a['id']}"]["speed"])]
        if t["plc.CycleTime"] is None:
            bad.append("doba cyklu")
        t["plc.invalid"] = bad
        if bad and bad != self.tags.get("plc.invalid"):
            log.warning("PLC posílá neplatné číslo (NaN): %s", ", ".join(bad))
        self.tags.update(t)


# ====================================================================== simulované PLC

class SimPlc:
    """snap7 server s DB NR_HMI a jednoduchým programem stroje.

    nrote-core se k němu připojuje stejným adaptérem jako ke skutečnému PLC,
    takže simulace prověří celou cestu včetně rozložení DB.
    """

    def __init__(self, cfg, port=10102):
        self.cfg = cfg
        self.port = port
        _, _, self.lay = build(cfg)
        self.db = bytearray(self.lay.size)
        self.s(f"Header.IfVersion", IF_VERSION)
        self.s("Header.LayoutHash", self.lay.hash)
        self.server = None
        self.alarm_idx = {a["code"]: a["index"] for a in cfg["alarms"]}
        self.alarm_kind = {a["code"]: a["kind"] for a in cfg["alarms"]}
        self.warn_idx = {a["code"]: a["index"] for a in cfg["warnings"]}
        self.state = "stopped"
        self.homed = False
        self.step = 0
        self.phase = 0.0
        self.cycle_s = 6.0
        self.cyc_t = 0.0
        self.stop_req = False
        self.single = False
        self.total_stop = False
        self.random_faults = True
        self.last_seq = 0
        self.armed = False
        self.arm_count = 0
        self.last_rseq = 0
        self.last_life = None
        self.life_t = time.monotonic()
        self.hmi_ok = False
        self.speed = 100
        self.act = {}

    def g(self, p):
        return self.lay.get(self.db, p)

    def s(self, p, v):
        self.lay.set(self.db, p, v)

    def start(self):
        import snap7
        from snap7.type import SrvArea
        self.server = snap7.Server(log=False)
        self.server.register_area(SrvArea.DB, self.cfg["plc"]["db"], self.db)
        self.server.start(tcp_port=self.port)
        log.info("Simulované PLC naslouchá na portu %s (DB%s, %d B)", self.port, self.cfg["plc"]["db"], len(self.db))

    def stop(self):
        if self.server:
            self.server.stop()
            self.server.destroy()

    # --- alarmy
    def alarm(self, code, on=True):
        if code in self.alarm_idx:
            self.s(f"Plc.Alarm[{self.alarm_idx[code]}]", on)
        elif code in self.warn_idx:
            self.s(f"Plc.Warning[{self.warn_idx[code]}]", on)

    def active(self):
        return [c for c, i in self.alarm_idx.items() if self.g(f"Plc.Alarm[{i}]")]

    def clear_alarms(self):
        for i in self.alarm_idx.values():
            self.s(f"Plc.Alarm[{i}]", False)
        for i in self.warn_idx.values():
            self.s(f"Plc.Warning[{i}]", False)

    def set_total_stop(self, on: bool):
        self.total_stop = on
        if on:
            self.alarm("E001")
            self.state, self.homed = "total_stop", False

    # --- program stroje
    async def run(self):
        dt = 0.05
        while True:
            self.cycle(dt)
            await asyncio.sleep(dt)

    def cycle(self, dt):
        now = time.monotonic()
        life = self.g("Hmi.HmiLife")
        life_new = life != self.last_life
        if life_new:
            self.last_life, self.life_t = life, now
        ok = now - self.life_t < 1.0
        if self.hmi_ok and not ok and self.state in ("run", "stopping", "homing"):
            self.alarm("E003")
            self.stop_req = True
        self.hmi_ok = ok
        pl = self.g("Header.PlcLife")
        self.s("Header.PlcLife", 0 if pl >= 30000 else pl + 1)

        # stejně jako NR_HmiInterface: po startu a po výpadku se příkaz jen převezme
        seq = self.g("Hmi.CmdSeq")
        armed = self.armed and ok
        if not ok:
            self.armed, self.arm_count = False, 0
        elif not self.armed:
            self.arm_count += life_new
            self.armed = self.arm_count >= 2
        if seq != self.last_seq:
            self.last_seq = seq
            res = self.command(self.g("Hmi.CmdCode"), self.g("Hmi.CmdArg")) if armed else -2
            self.s("Plc.CmdResult", res)
            self.s("Plc.CmdAckSeq", seq)
        rs = self.g("Hmi.RecipeSeq")
        if armed and rs != self.last_rseq:
            self.last_rseq = rs
            if self.g("Hmi.RecipeNumber") > 0:
                self.s("Plc.ActiveRecipe", self.g("Hmi.RecipeNumber"))
                self.s("Plc.RecipeAckSeq", rs)
        self.speed = self.g("Hmi.SpeedOverride") or 100

        act = self.active()
        blocking = any(self.alarm_kind[c] == "error" for c in act)
        material = any(self.alarm_kind[c] == "material" for c in act)
        if self.total_stop:
            self.state = "total_stop"
        elif blocking and self.state in ("run", "stopping", "ready", "homing", "stopped"):
            self.state, self.stop_req = "error", False
        elif material and self.state in ("run", "stopping"):
            self.state = "material"

        if self.state == "homing":
            self.phase += dt / 2.0
            if self.phase >= 1:
                self.phase, self.step, self.homed, self.state = 0.0, 0, True, "ready"
        elif self.state in ("run", "stopping"):
            n = max(1, len(self.cfg["steps"]))
            step_s = self.cycle_s / n / max(0.1, self.speed / 100)
            self.phase += dt / step_s
            self.cyc_t += dt
            if self.phase >= 1:
                self.phase = 0.0
                self.step += 1
                if self.step >= n:
                    self.step = 0
                    self.s("Plc.CycleTime", self.cyc_t)
                    self.cyc_t = 0.0
                    if random.random() < 0.03:
                        self.s("Plc.BadParts", self.g("Plc.BadParts") + 1)
                    else:
                        self.s("Plc.GoodParts", self.g("Plc.GoodParts") + 1)
                    if self.random_faults:
                        r = random.random()
                        if r < 0.02:
                            self.alarm("E201")
                        elif r < 0.04:
                            self.alarm("M110")
                        elif r < 0.07:
                            self.alarm("W115")
                    if self.stop_req or self.single:
                        self.state, self.stop_req, self.single = "ready", False, False
        self.s("Plc.State", C.STATE_IDS[self.state])
        self.s("Plc.Step", self.step)
        self.s("Plc.StopRequested", self.stop_req)
        self.s("Plc.TotalStop", self.total_stop)
        self.s("Plc.Homed", self.homed)
        self._actuators(dt)

    def command(self, code, arg):
        name = {v: k for k, v in C.COMMANDS.items()}.get(code)
        st = self.state
        if name == "start":
            if st == "run" and self.stop_req:
                self.stop_req = False
                return 0
            if st != "ready":
                return -10   # není připraven (výchozí poloha / porucha)
            self.state, self.stop_req, self.phase = "run", False, 0.0
        elif name == "single":
            if st != "ready":
                return -10
            self.state, self.single = "run", True
        elif name == "stop":
            if st == "run":
                self.stop_req = True
            elif st == "homing":
                self.state = "stopped"
        elif name == "tstop":
            if not self.total_stop:
                self.state, self.homed, self.stop_req = "tstop", False, False
                self.alarm("E002")
        elif name == "ack":
            if self.total_stop:
                return -20
            for c in self.active():
                self.alarm(c, False)
            for c in self.warn_idx:
                self.alarm(c, False)
            if st in ("error", "tstop", "total_stop"):
                self.state = "ready" if self.homed else "stopped"
            elif st == "material":
                self.state = "run"
        elif name == "home":
            if st not in ("stopped", "ready"):
                return -10
            self.state, self.phase = "homing", 0.0
        elif name == "speed":
            self.speed = int(arg)
        elif name in ("f1", "f2", "f3", "f4", "recipe"):
            pass
        else:
            return -1
        return 0

    def _actuators(self, dt):
        n = max(1, len(self.cfg["steps"]))
        prog = (self.step + self.phase) / n
        running = self.state in ("run", "stopping", "homing", "material")
        midx, mcmd = self.g("Hmi.ManualIndex"), self.g("Hmi.ManualCmd")
        mspd, mtgt = self.g("Hmi.ManualSpeed"), self.g("Hmi.ManualTarget")
        manual_ok = self.hmi_ok and self.state in ("stopped", "ready", "manual") and not self.total_stop
        if manual_ok and mcmd and self.state == "ready":
            self.state, self.homed = "stopped", False      # ruční pohyb ruší výchozí polohu
        for a in self.cfg["actuators"]:
            k = a["index"]
            p = f"Plc.Actuator[{k}]."
            st = self.act.setdefault(k, {"work": False, "pos": 0.0, "move": 0.0, "hz": 0.0})
            cmd = mcmd if (manual_ok and midx == k) else 0
            self.s(p + "Manual", bool(cmd))
            if a["type"] == "cylinder":
                if running:
                    want = False if self.state == "homing" else (self.step + k) % 3 == 0
                elif cmd in (3, 4):
                    want = cmd == 3
                else:
                    want = st["work"]
                if want != st["work"]:
                    st["work"], st["move"] = want, 0.4
                st["move"] = max(0.0, st["move"] - dt)
                moving = st["move"] > 0
                self.s(p + "Status", 1 if moving else (3 if st["work"] else 2))
                self.s(p + "Sensor[0]", not moving and not st["work"])
                if len(a["sensors"]) > 1:
                    self.s(p + "Sensor[1]", not moving and st["work"])
            elif a["type"] == "motor":
                if running:
                    st["hz"] = 35.0 if self.state in ("run", "stopping") else 0.0
                else:
                    st["hz"] = (mspd or 20.0) * (1 if cmd == 1 else -1 if cmd == 2 else 0)
                self.s(p + "Pos", st["hz"])
                self.s(p + "Speed", st["hz"])
                self.s(p + "Status", 1 if st["hz"] else 0)
            elif a["type"] in ("axis", "rotary"):
                rot = a["type"] == "rotary"
                if running:
                    st["pos"] = (prog * 360.0) % 360 if rot else (200 - 180 * math.cos(prog * 2 * math.pi))
                    if self.state == "homing":
                        st["pos"] = 0.0
                    v = 1.0
                else:
                    sp = mspd or (30.0 if rot else 50.0)
                    v = 0.0
                    if cmd in (1, 2):
                        v = sp * (1 if cmd == 1 else -1)
                        st["pos"] += v * dt
                    elif cmd in (4, 5):
                        tgt = 0.0 if cmd == 4 else mtgt
                        d = tgt - st["pos"]
                        step = sp * 2 * dt
                        st["pos"] = tgt if abs(d) <= step else st["pos"] + math.copysign(step, d)
                        v = 0.0 if st["pos"] == tgt else sp
                    if not rot:
                        st["pos"] = max(0.0, min(400.0, st["pos"]))
                self.s(p + "Pos", st["pos"] % 360 if rot else st["pos"])
                self.s(p + "Speed", v)
                at0 = abs(st["pos"] % 360 if rot else st["pos"]) < (5 if rot else 1)
                self.s(p + "Status", 1 if v else (2 if at0 else 0))
                if a["sensors"]:
                    self.s(p + "Sensor[0]", at0)
            self.s(p + "Ready", True)
            self.s(p + "Error", False)
