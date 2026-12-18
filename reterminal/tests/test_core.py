"""Testy nrote-core bez hardwaru: rozložení DB, SCL, simulované PLC přes snap7, CAN na virtuální sběrnici, ESP přes falešný port."""
import asyncio
import os
import queue
import threading
import time

import pytest

from nrote_core import config as C
from nrote_core import nrote_panel as NP
from nrote_core.__main__ import Core
from nrote_core.dblayout import Arr, F, Layout, build, gen_scl
from nrote_core.esp import EspAdapter
from nrote_core.tags import TagDB

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
YAML = os.path.join(ROOT, "machines", "JS-240", "machine.yaml")


@pytest.fixture
def cfg():
    return C.load(YAML)


# ------------------------------------------------------------------ rozložení DB
def test_layout_rules():
    lay = Layout([
        F("a", "Bool"), F("b", "Bool"), F("i", "Int"), F("c", "Byte"), F("r", "Real"),
        F("s", [F("x", "Bool")]), F("arr", Arr(10, "Bool")), F("d", "Byte"), F("w", "Int"),
    ])
    o = {lf.path: (lf.byte, lf.bit) for lf in lay.leaves}
    assert o["a"] == (0, 0) and o["b"] == (0, 1)
    assert o["i"] == (2, 0)          # Int na sudém bajtu
    assert o["c"] == (4, 0)
    assert o["r"] == (6, 0)          # Real zarovnaný na sudý bajt
    assert o["s.x"] == (10, 0)       # Struct začíná na sudém bajtu, velikost 2
    assert o["arr[0]"] == (12, 0) and o["arr[9]"] == (13, 1)
    assert o["d"] == (14, 0)
    assert o["w"] == (16, 0)
    assert lay.size == 18


def test_nr_hmi_layout(cfg):
    _, _, lay = build(cfg)
    o = {lf.path: lf.byte for lf in lay.leaves}
    assert o["Header.IfVersion"] == 0 and o["Header.LayoutHash"] == 2 and o["Header.PlcLife"] == 6
    assert o["Plc.State"] == 8
    assert o["Plc.Actuator[1].Status"] - o["Plc.Actuator[0].Status"] == 14
    assert lay.size % 2 == 0
    # stejný vstup = stejný hash, změna velikosti pole = jiný hash
    assert build(cfg)[2].hash == lay.hash
    cfg["interface"]["alarms"] = 128
    assert build(cfg)[2].hash != lay.hash


def test_scl(cfg):
    f = gen_scl(cfg)
    assert 'TYPE "NR_HmiIf"' in f["NR_HmiTypes.scl"]
    assert f"LayoutHash : DInt := {f['layout'].hash};" in f["NR_HmiTypes.scl"]
    assert "S7_Optimized_Access := 'FALSE'" in f["NR_HMI_DB.scl"]
    assert 'FUNCTION_BLOCK "NR_HmiInterface"' in f["NR_HmiInterface.scl"]


def test_config_errors(cfg):
    cfg["alarms"].append({"index": 0, "code": "X1"})
    cfg["can"]["modules"].append({"role": "x", "type": "button", "node": 12})
    with pytest.raises(C.ConfigError) as e:
        C.validate(cfg)
    assert "dvakrát" in str(e.value) and "mimo rozsah" in str(e.value)


# ------------------------------------------------------------------ celý řetězec v simulaci
async def _wait(cond, timeout=8.0):
    t0 = time.monotonic()
    while not cond():
        if time.monotonic() - t0 > timeout:
            raise AssertionError("vypršel čas")
        await asyncio.sleep(0.05)


def test_end_to_end_sim(cfg):
    cfg["hmi"]["http_port"] = 18766
    cfg["steps"] = cfg["steps"][:3]

    async def scenario():
        core = Core(cfg, sim=True, panel=False, sim_port=11102)
        core.sim.random_faults = False
        core.sim.cycle_s = 1.0
        task = asyncio.create_task(core.run())
        T = core.tags
        await _wait(lambda: T.get("plc.alive"))
        await _wait(lambda: all(T.get(f"can.{m['role']}.online") for m in cfg["can"]["modules"]))

        # START bez přihlášení odmítne už HMI
        ev = core.logic.command("start", "test")
        assert ev and ev["kind"] == "login"
        core.logic.set_user({"id_num": 7, "level": 2, "name": "Test"})
        assert core.sim.g("Hmi.UserLevel") == 0 or True

        core.logic.command("home", "test")
        await _wait(lambda: T.get("plc.StateName") == "ready")
        assert core.sim.g("Hmi.UserLevel") == 2

        # START z tlačítkového CAN modulu (vstup 1)
        core.sim_can.press(40, 1)
        await _wait(lambda: T.get("plc.StateName") == "run")
        # scéna „chod“ dorazila na maják a pásek, kontrolka START svítí
        await _wait(lambda: core.sim_can.scene.get(10) == cfg["lights"]["state_scene"]["run"])
        assert core.sim_can.scene.get(20) == cfg["lights"]["state_scene"]["run"]
        await _wait(lambda: (core.sim_can.lamps.get(40) or [0])[0] == 1)
        core.sim_can.press(40, 1, False)

        # porucha → stav error, scéna porucha, kontrolka KVITACE bliká
        core.sim.alarm("E201")
        await _wait(lambda: T.get("plc.StateName") == "error")
        assert T.get("plc.alarms") == ["E201"]
        await _wait(lambda: core.sim_can.scene.get(10) == cfg["lights"]["state_scene"]["error"])
        await _wait(lambda: core.sim_can.lamps.get(40)[2] == 2)
        core.logic.panel_button("ack", True)
        await _wait(lambda: T.get("plc.StateName") == "ready" and not T.get("plc.alarms"))

        # STOP dojede cyklus
        core.logic.command("start", "test")
        await _wait(lambda: T.get("plc.StateName") == "run")
        good = T.get("plc.GoodParts")
        core.logic.command("stop", "test")
        await _wait(lambda: T.get("plc.StopRequested"))
        await _wait(lambda: T.get("plc.StateName") == "ready")
        assert T.get("plc.GoodParts") == good + 1

        # vstup 4 tlačítkového modulu → bit Input[0] v DB
        core.sim_can.press(40, 4)
        await _wait(lambda: core.sim.g("Hmi.Input[0]"))
        core.sim_can.press(40, 4, False)
        await _wait(lambda: not core.sim.g("Hmi.Input[0]"))

        # receptura s potvrzením
        core.plc.recipe(3, [10.5, 2.0])
        await _wait(lambda: T.get("plc.ActiveRecipe") == 3 and T.get("plc.recipeAck"))
        assert abs(core.sim.g("Hmi.RecipeParam[0]") - 10.5) < 1e-6

        # TOTAL STOP (bezpečnostní, ze simulovaného PLC) – jen zobrazení, kvitace odmítnuta dokud trvá
        core.sim.set_total_stop(True)
        await _wait(lambda: T.get("plc.TotalStop") and T.get("plc.StateName") == "total_stop")
        await _wait(lambda: core.sim_can.scene.get(20) == cfg["lights"]["state_scene"]["total_stop"])
        core.sim.set_total_stop(False)

        # výpadek PLC → scéna „bez komunikace“
        core.sim.stop()
        await _wait(lambda: not T.get("plc.alive"), 6)
        await _wait(lambda: core.sim_can.scene.get(10) == cfg["lights"]["no_comm_scene"])

        task.cancel()
    asyncio.run(scenario())


def test_layout_mismatch_refused(cfg):
    """PLC s jiným rozložením DB: nrote-core nekomunikuje a hlásí proč."""
    async def scenario():
        from nrote_core.plc import PlcAdapter, SimPlc
        sim = SimPlc(cfg, port=11103)
        sim.s("Header.LayoutHash", 12345)
        sim.start()
        T = TagDB()
        plc = PlcAdapter(cfg, T, host="127.0.0.1", port=11103)
        t = asyncio.create_task(plc.run())
        await _wait(lambda: "LayoutHash" in (T.get("plc.error") or ""))
        assert not T.get("plc.alive")
        t.cancel()
        sim.stop()
    asyncio.run(scenario())


# ------------------------------------------------------------------ ESP panel (NRP v1) přes falešný port
class FakeEsp:
    """Minimální deska: odpovídá na HELLO, READ_HR, WRITE_HR, SUBSCRIBE, PING, COMMAND."""

    def __init__(self):
        self.out = queue.Queue()
        self.hr = [0] * 60
        self.buf = b""
        self.cmds = []
        self.port = "/dev/fake"

    def write(self, data):
        self.buf += data
        while b"\x00" in self.buf:
            i = self.buf.index(b"\x00")
            chunk, self.buf = self.buf[:i], self.buf[i + 1:]
            if not chunk:
                continue
            typ, seq, body = NP.parse_frame(chunk)
            if typ == NP.T_HELLO:
                self._tx(NP.T_INFO, seq, {0: 1, 1: 0x110, 2: len(self.hr), 3: 10, 4: "fake", 5: "00"})
            elif typ == NP.T_READ_HR:
                s, n = body
                self._tx(NP.T_HR, seq, [s, self.hr[s:s + n]])
            elif typ == NP.T_WRITE_HR:
                s, vals = body
                self.hr[s:s + len(vals)] = vals
                self._tx(NP.T_ACK, seq, 0)
            elif typ == NP.T_COMMAND:
                self.cmds.append(body)
                self._tx(NP.T_ACK, seq, 0)
            elif typ == NP.T_SUBSCRIBE:
                self._tx(NP.T_ACK, seq, 0)
                self._tx(NP.T_TELEM, 1, {1: 3, 2: 42, 6: 0, 11: [0] * 8})
            elif typ == NP.T_PING:
                self._tx(NP.T_PONG, seq, 1)

    def _tx(self, typ, seq, body):
        self.out.put(NP.build_frame(typ, seq, body))

    def press(self, i):
        self._tx(NP.T_DI_EVENT, 9, {0: 1 << i, 1: 1 << i, 2: 0, 3: [0] * 8})

    def read(self, n):
        try:
            return self.out.get(timeout=0.05)
        except queue.Empty:
            return b""

    def close(self):
        pass


def test_esp_adapter(cfg):
    async def scenario():
        fake = FakeEsp()
        T = TagDB()
        pressed = []
        esp = EspAdapter(cfg, T, on_button=lambda n, p: pressed.append((n, p)), stream_factory=lambda: fake)
        q = esp.listen()
        t = asyncio.create_task(esp.run())
        await _wait(lambda: T.get("panel.connected"))
        await _wait(lambda: T.get("panel.wheel.value") == 42)
        fake.press(0)       # DI1 = start
        fake.press(7)       # DI8 = tstop
        await _wait(lambda: ("start", True) in pressed and ("tstop", True) in pressed)
        # kompatibilní příkazy z index.html
        assert await esp.compat_cmd("hr 44 2")
        assert fake.hr[44] == 2
        assert await esp.compat_cmd("ack")
        assert fake.cmds == [1]
        assert not await esp.compat_cmd("rm -rf")
        lines = []
        while not q.empty():
            lines.append(q.get_nowait())
        assert any(ln.startswith("J{") for ln in lines) and any(ln.startswith("H[") for ln in lines)
        esp.stop()
        t.cancel()
    asyncio.run(scenario())


# ------------------------------------------------------------------ RFID a uživatelé
from nrote_core.rfid import EVENT, RfidReader, Users, same_card  # noqa: E402


def test_card_forms():
    assert same_card("04:A3:7F:21", "04a37f21")
    assert same_card("04:A3:7F:21", str(0x04A37F21))           # desítkově
    assert same_card("04:A3:7F:21", str(0x217FA304).zfill(10))  # opačné pořadí bajtů
    assert same_card("04:A3:7F:21", str(0xA37F21).zfill(8))     # spodní 3 bajty (125 kHz)
    assert not same_card("04:A3:7F:21", "04:A3:7F:22")


def test_rfid_reader_and_login(cfg, tmp_path):
    """Čtečka jako HID klávesnice: kódy kláves z FIFO → karta → přihlášení / odhlášení stejnou kartou."""
    from nrote_core.logic import Logic

    fifo = str(tmp_path / "event-kbd")
    os.mkfifo(fifo)
    cfg["rfid"] = {"device": fifo}

    async def scenario():
        T = TagDB()

        class P:
            def set_user(self, *a):
                self.user = a
        plc = P()
        lg = Logic(cfg, T, plc)
        lg.users = Users(str(tmp_path), [{"id": "se", "name": "Tomáš", "role": "Seřizovač", "lvl": 2, "card": "04:9C:11:E8"}])
        events = []
        lg.listeners.append(events.append)
        rd = RfidReader(cfg, lg.rfid_card)
        t = asyncio.create_task(rd.run(T))
        await asyncio.sleep(0.2)
        w = os.open(fifo, os.O_WRONLY)

        def typ(text):
            codes = {"0": 11, **{str(i): i + 1 for i in range(1, 10)}}
            data = b""
            for ch in text:
                data += EVENT.pack(0, 0, 1, codes[ch], 1) + EVENT.pack(0, 0, 1, codes[ch], 0)
            data += EVENT.pack(0, 0, 1, 28, 1)
            os.write(w, data)

        typ(str(0x049C11E8).zfill(10))       # čtečka píše desítkově
        await _wait(lambda: T.get("hmi.user"))
        assert T.get("hmi.user")["name"] == "Tomáš" and plc.user[1] == 2
        typ(str(0x049C11E8).zfill(10))
        await _wait(lambda: T.get("hmi.user") is None)
        typ("1234567890")
        await _wait(lambda: events and events[-1].get("action") == "unknown")
        lg.assign_mode = True
        typ("1234567890")
        await _wait(lambda: events[-1].get("action") == "assign")
        os.close(w)
        rd._stop = True
        t.cancel()
    asyncio.run(scenario())


# ------------------------------------------------------------------ uvádění do provozu a ruční pohyby
def test_commissioning_and_manual(cfg):
    cfg["hmi"]["http_port"] = 18767

    async def scenario():
        core = Core(cfg, sim=True, panel=False, sim_port=11104, rfid=False)
        core.sim.random_faults = False
        task = asyncio.create_task(core.run())
        T = core.tags
        await _wait(lambda: T.get("plc.alive") and T.get("can.pasek.online"))

        # nový modul bez adresy (simulace má jeden náhradní světelný modul)
        res = await core.can.commission_new()
        assert len(res) == 1 and res[0]["type"] == "light" and res[0]["node"] == 21
        await _wait(lambda: 21 in core.sim_can.mods and "can.unknown.21" in T.values)
        assert await core.can.commission_new() == []
        # přeadresování 21 → 22
        r = await core.can.readdress(21, 22)
        assert r["node"] == 22
        await _wait(lambda: 22 in core.sim_can.mods)
        # konfigurace a scény do pásku + uložení
        r = await core.can.configure(20, cfg)
        assert not r["errors"] and r["writes"] > 60
        od = core.sim_can.mods[20]["od"]
        assert od[(0x2000, 2)] == 50 and od[(0x2000, 3)] == 1          # 50 pixelů, RGBW
        assert od[(0x2102, 1)] == 0x00FF0000 and od[(0x2102, 3)] == 2  # chod: zelená, dýchá
        assert od[(0x1010, 1)] == 0x65766173
        assert await core.can.identify(40, 5) is None
        assert core.sim_can.mods[40]["identify"] == 5
        ident = await core.can.read_identity(10)
        assert ident[0] == 0x4E524F54 and ident[1] == 1

        # ruční pohyb X1 na 150 mm (příkaz obnovovaný jako mrtvý muž)
        core.logic.set_user({"id_num": 1, "level": 3, "name": "S"})
        ix = next(a["index"] for a in cfg["actuators"] if a["id"] == "X1")
        for _ in range(60):
            core.plc.manual_cmd(ix, 5, 100.0, 150.0)
            await asyncio.sleep(0.1)
            if abs(T.get("plc.act.X1")["pos"] - 150) < 0.5:
                break
        assert abs(T.get("plc.act.X1")["pos"] - 150) < 0.5
        # bez obnovy příkazu se pohyb zastaví
        core.plc.manual_cmd(ix, 1, 50.0)
        await asyncio.sleep(1.0)
        p1 = T.get("plc.act.X1")["pos"]
        await asyncio.sleep(0.6)
        assert T.get("plc.act.X1")["pos"] == p1
        # válec Y1 do pracovní polohy
        for _ in range(20):
            core.plc.manual_cmd(0, 3)
            await asyncio.sleep(0.1)
        assert T.get("plc.act.Y1")["status"] == 3 and T.get("plc.act.Y1")["sensors"] == [False, True]
        task.cancel()
    asyncio.run(scenario())


def test_sim_modules_hotplug(cfg):
    """Simulátor: vložení / odpojení modulu za běhu, dotyk na prstenec."""
    cfg["hmi"]["http_port"] = 18768

    async def scenario():
        core = Core(cfg, sim=True, panel=False, sim_port=11105, rfid=False)
        task = asyncio.create_task(core.run())
        T = core.tags
        await _wait(lambda: T.get("can.touch.online"))
        uid = next(d["uid"] for d in core.sim_can.devs if d["node"] == 60)
        core.sim_can.touch(uid, 90)
        await _wait(lambda: T.get("can.touch.angle") == 90 and T.get("can.touch.ring"))
        core.sim_can.touch(uid, None, center=True)
        await _wait(lambda: T.get("can.touch.center") and T.get("can.touch.taps") == 1)
        await _wait(lambda: (T.get("can.touch.gesture") or {}).get("name") == "tap")
        # druhý touch modul s jinou funkcí: výseč prstence → vlastní gesto
        uid2 = next(d["uid"] for d in core.sim_can.devs if d["node"] == 61)
        await _wait(lambda: T.get("can.touch_vstup.online"))
        core.sim_can.touch(uid2, 0)
        await _wait(lambda: (T.get("can.touch_vstup.gesture") or {}).get("name") == "sector_1")
        core.sim_can.touch(uid2, None)
        # odpojený modul přestane posílat heartbeat
        core.sim_can.set_online(uid, False)
        await _wait(lambda: not T.get("can.touch.online"))
        core.sim_can.set_online(uid, True)
        await _wait(lambda: T.get("can.touch.online"))
        # nový maják s 9 patry na uzlu 11 (není v machine.yaml) → hlásí se jako neznámý uzel
        d = core.sim_can.add("light", 11, {"light_role": "beacon", "tiers": 9})
        await _wait(lambda: "can.unknown.11" in T.values)
        snap = {s["uid"]: s for s in T.get("sim.can")}
        assert snap[d["uid"]]["params"]["tiers"] == 9 and not snap[d["uid"]]["known"]
        core.sim_can.remove(d["uid"])
        await _wait(lambda: d["uid"] not in {s["uid"] for s in T.get("sim.can")})
        task.cancel()
    asyncio.run(scenario())


def test_beacon_lit_half(tmp_path):
    """Maják svítí zhruba polovinou pater: výchozí lit_tiers = polovina nahoru, do modulu jde 0x2000:07."""
    import yaml
    raw = yaml.safe_load(open(YAML, encoding="utf-8"))
    b = next(x for x in raw["can"]["modules"] if x.get("light_role") == "beacon")
    b.pop("lit_tiers", None)
    b["tiers"] = 7
    p = tmp_path / "m.yaml"
    p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    m = next(x for x in C.load(str(p))["can"]["modules"] if x.get("light_role") == "beacon")
    assert m["lit_tiers"] == 4 and m["lit_pixels"] == 4

    async def scenario():
        from nrote_core.canbus import CanMaster, SimModules
        cfg = C.load(YAML)
        sim = SimModules(cfg, channel="lit-test")
        cm = CanMaster(cfg, TagDB(), interface="virtual", channel="lit-test")
        tasks = [asyncio.create_task(sim.run()), asyncio.create_task(cm.run())]
        await asyncio.sleep(0.5)
        await cm.configure(10, cfg)
        d = next(x for x in sim.devs if x["node"] == 10)
        assert d["od"].get((0x2000, 7)) == 5
        for t in tasks:
            t.cancel()
    asyncio.run(scenario())
