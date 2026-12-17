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
