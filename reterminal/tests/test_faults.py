"""Výpadky a restarty: žádný příkaz se nesmí provést bez nového stisku, žádný vstup nesmí zůstat viset.

Simulované PLC tu počítá skutečný text bloku NR_HmiInterface.scl (viz scl_mini.py)."""
import asyncio
import json
import math
import os
import time

import can
import pytest
from scl_mini import Fb

from nrote_core import config as C
from nrote_core.__main__ import main
from nrote_core.canbus import CanMaster
from nrote_core.dblayout import gen_scl
from nrote_core.logic import Logic
from nrote_core.plc import PlcAdapter, SimPlc
from nrote_core.rfid import DEMO_USERS, Users
from nrote_core.tags import TagDB
from nrote_core.web import _json
from test_core import YAML, _wait

NAMES = {"CmdStart": "start", "CmdStop": "stop", "CmdAck": "ack", "CmdHome": "home", "CmdTStop": "tstop"}


class FbPlc(SimPlc):
    def __init__(self, cfg, port):
        super().__init__(cfg, port=port)
        self.fb = Fb(gen_scl(cfg)["NR_HmiInterface.scl"], self.g, self.s)
        self.running, self.pulses, self.recipes = True, [], []

    def stop_run(self):
        """Přechod STOP → RUN: DB NR_HMI je NON_RETAIN, spojení S7 zůstává."""
        for part in ("Plc", "Hmi"):
            a, b = self.lay.range_of(part)
            self.db[a:b] = bytes(b - a)
        self.fb.cold_start()
        self.running = True

    def cycle(self, dt):
        if not self.running:
            return
        self.fb.scan()
        self.pulses += [n for k, n in NAMES.items() if self.fb.v[k]]
        if self.fb.v["RecipeNew"]:
            self.recipes.append([round(self.g(f"Hmi.RecipeParam[{i}]"), 3) for i in range(3)])

    async def run(self):
        while True:
            self.cycle(0.01)
            await asyncio.sleep(0.01)


class Rig:
    def __init__(self, port):
        self.cfg = C.load(YAML)
        self.sim = FbPlc(self.cfg, port)
        self.tags = TagDB()
        self.plc = PlcAdapter(self.cfg, self.tags, host="127.0.0.1", port=port)
        self.logic = Logic(self.cfg, self.tags, self.plc)
        self.logic.user = {"id": 1, "level": 2}

    async def __aenter__(self):
        self.sim.start()
        self.ts = [asyncio.create_task(self.sim.run()), asyncio.create_task(self.plc.run())]
        await self.alive()
        await asyncio.sleep(0.4)
        return self

    async def alive(self):
        await _wait(lambda: self.tags.get("plc.alive"))

    async def __aexit__(self, *a):
        self.plc.stop()
        for t in self.ts:
            t.cancel()
        await asyncio.sleep(0.2)
        self.sim.stop()

    def events(self):
        return [e["text"] for e in self.logic.events]


@pytest.mark.parametrize("stop_s", [0.3, 1.6])
def test_plc_restart_does_not_repeat_command(stop_s):
    async def go():
        async with Rig(11201 + int(stop_s)) as r:
            r.logic.command("start", "t")
            await _wait(lambda: r.sim.pulses == ["start"])
            r.sim.running = False
            await asyncio.sleep(stop_s)
            r.sim.stop_run()
            await r.alive()
            await asyncio.sleep(1.5)
            assert r.sim.pulses == ["start"]
            r.logic.command("start", "t")            # nový stisk se provede
            await _wait(lambda: r.sim.pulses == ["start", "start"])
    asyncio.run(go())


def test_fb_alone_refuses_old_command():
    """Blok sám (bez druhé pojistky v HMI): v DB je po startu PLC starý START."""
    cfg = C.load(YAML)
    plc = SimPlc(cfg, port=0)
    fb = Fb(gen_scl(cfg)["NR_HmiInterface.scl"], plc.g, plc.s)
    plc.s("Hmi.CmdCode", 1)
    started = []
    for life in range(1, 30):
        plc.s("Hmi.HmiLife", life)
        if life >= 2:
            plc.s("Hmi.CmdSeq", 7)           # roztržený zápis: pořadové číslo dorazí později než čítač
        for _ in range(3):
            fb.scan()
            started.append(fb.v["CmdStart"])
    assert not any(started) and plc.g("Plc.CmdAckSeq") == 7 and plc.g("Plc.CmdResult") == -2
    plc.s("Hmi.CmdSeq", 8)
    fb.scan()
    assert fb.v["CmdStart"] and plc.g("Plc.CmdResult") == 0


def test_commands_pressed_while_plc_stopped_expire():
    async def go():
        async with Rig(11204) as r:
            r.sim.running = False
            await asyncio.sleep(0.15)
            r.logic.command("start", "t")
            r.logic.command("start", "t")
            await asyncio.sleep(2.5)
            assert not r.plc.cmdq and r.plc.pending is None
            r.sim.running = True                     # bez smazání DB, horší případ
            await r.alive()
            await asyncio.sleep(1)
            assert r.sim.pulses == []
            assert any("neprovedeno" in t for t in r.events())
    asyncio.run(go())


def test_frozen_read_is_offline_within_life_timeout():
    async def go():
        async with Rig(11205) as r:
            orig, hang = r.plc._read, [True]

            async def read(a, b):
                while hang[0]:
                    await asyncio.sleep(0.01)
                return await orig(a, b)
            r.plc._read = read
            await asyncio.sleep(0.5)
            r.logic.command("start", "t")            # ještě se neví, že PLC neodpovídá
            await asyncio.sleep(0.8)
            assert r.tags.get("plc.alive") is False
            assert r.logic.command("start", "t")["kind"] == "warn"
            hang[0] = False
            await r.alive()
            await asyncio.sleep(0.8)
            assert r.sim.pulses == []
    asyncio.run(go())


def test_stop_cancels_waiting_commands():
    async def go():
        async with Rig(11206) as r:
            for n in ("ack", "start", "stop"):
                r.logic.command(n, "t")
            await _wait(lambda: "stop" in r.sim.pulses)
            await asyncio.sleep(0.5)
            assert "start" not in r.sim.pulses
    asyncio.run(go())


def test_recipe_survives_restarts():
    async def go():
        async with Rig(11207) as r:
            r.plc.recipe(3, [50, 1.5, 200])
            await _wait(lambda: r.sim.recipes == [[50, 1.5, 200]])
            r.ts.pop().cancel()                      # restart služby
            r.plc.stop()
            await asyncio.sleep(0.3)
            r.tags = TagDB()
            r.plc = PlcAdapter(r.cfg, r.tags, host="127.0.0.1", port=11207)
            r.ts.append(asyncio.create_task(r.plc.run()))
            await r.alive()
            await asyncio.sleep(0.3)
            r.sim.stop_run()                         # a potom restart PLC
            await _wait(lambda: len(r.sim.recipes) == 2)
            assert r.sim.recipes[1] == [50, 1.5, 200]
            for bad in ((0, [1.0]), (3, []), (3, [math.nan])):
                with pytest.raises(ValueError):
                    r.plc.recipe(*bad)
    asyncio.run(go())


def test_fb_ignores_empty_recipe():
    cfg = C.load(YAML)
    plc = SimPlc(cfg, port=0)
    fb = Fb(gen_scl(cfg)["NR_HmiInterface.scl"], plc.g, plc.s)
    plc.s("Hmi.RecipeSeq", 5)
    for life in range(1, 6):
        plc.s("Hmi.HmiLife", life)
        fb.scan()
        assert not fb.v["RecipeNew"]


def test_nan_from_plc():
    async def go():
        async with Rig(11208) as r:
            i = next(a["index"] for a in r.cfg["actuators"] if a["id"] == "X1")
            r.sim.s(f"Plc.Actuator[{i}].Pos", math.nan)
            await _wait(lambda: r.tags.get("plc.invalid") == ["X1"])
            assert r.tags.get("plc.act.X1")["pos"] is None
            r.sim.s(f"Plc.Actuator[{i}].Pos", 12.5)
            await _wait(lambda: r.tags.get("plc.invalid") == [])
            assert r.tags.get("plc.act.X1")["pos"] == 12.5
    asyncio.run(go())
    strict = json.loads(_json({"a": [math.inf, 1.5]}), parse_constant=lambda c: pytest.fail(c))
    assert strict == {"a": [None, 1.5]}


def test_stop_overtakes_unacknowledged_command():
    """PLC nepotvrzuje: STOP nesmí čekat 2 s, až vyprší předchozí příkaz."""
    async def go():
        async with Rig(11209) as r:
            fb_scan, r.sim.fb.scan = r.sim.fb.scan, lambda: r.sim.s("Header.PlcLife", (r.sim.g("Header.PlcLife") + 1) % 30000)
            r.logic.command("start", "t")
            await asyncio.sleep(0.3)
            r.logic.command("stop", "t")
            await asyncio.sleep(0.3)
            r.sim.fb.scan = fb_scan
            await _wait(lambda: r.sim.pulses)
            assert r.sim.pulses == ["stop"]
    asyncio.run(go())


def test_login_needed_for_motion():
    async def go():
        async with Rig(11210) as r:
            r.logic.user = None
            for n in ("start", "single", "home", "f1"):
                assert r.logic.command(n, "t")["kind"] == "login"
            r.logic.command("stop", "t")
            await _wait(lambda: r.sim.pulses == ["stop"])
    asyncio.run(go())


def test_web_rights(tmp_path):
    """Prohlížeč se nemůže přihlásit sám ani obejít úroveň; cizí stránka se nepřipojí."""
    from nrote_core.__main__ import Core
    from nrote_core.web import Web

    async def go():
        import aiohttp
        cfg = C.load(YAML)
        cfg["hmi"].update(http_port=18791, data_dir=str(tmp_path))
        core = Core(cfg, sim=False, panel=False, rfid=False)
        runner = await Web(core).start("127.0.0.1", 18791)
        async with aiohttp.ClientSession() as s:
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await s.ws_connect("http://127.0.0.1:18791/ws", headers={"Origin": "http://evil.example"})
            ws = await s.ws_connect("http://127.0.0.1:18791/ws", headers={"Origin": "http://127.0.0.1:18791"})

            async def ask(**m):
                await ws.send_json(m)
                await ws.send_json({"t": "ping"})
                got = []
                while True:
                    o = json.loads((await ws.receive(5)).data)
                    if o["t"] == "pong":
                        return got
                    got += [o] if o["t"] == "error" else []
            await ask(t="user", user={"id": "x", "name": "x", "level": 3})
            assert core.logic.user is None
            new = [{"id": "a", "name": "A", "lvl": 3, "card": "01020304"}]
            assert await ask(t="users", users=new) and await ask(t="manual", index=0, cmd=1)
            assert await ask(t="can", action="configure") and core.users.users == []
            core.logic.set_user({"id": "s", "name": "S", "level": 2})
            assert not await ask(t="manual", index=0, cmd=1) and await ask(t="users", users=new)
            core.logic.set_user({"id": "u", "name": "U", "level": 3})
            assert not await ask(t="users", users=new) and core.users.users == new
            core.tags.update({"plc.alive": True, "plc.StateName": "run"})
            assert "za chodu" in (await ask(t="can", action="configure"))[0]["error"]
            await ask(t="user", user=None)
            assert core.logic.user is None
            t0 = time.monotonic()
            await runner.cleanup()                   # otevřený displej nezdrží restart služby
            assert time.monotonic() - t0 < 5
    asyncio.run(go())


def test_dead_part_ends_service(tmp_path):
    from nrote_core.__main__ import Core

    async def go():
        cfg = C.load(YAML)
        cfg["hmi"].update(http_port=18792, data_dir=str(tmp_path))
        core = Core(cfg, sim=True, panel=False, sim_port=11211, rfid=False)

        async def broken():
            await asyncio.sleep(0.3)
            raise RuntimeError("zkouška")
        core.logic.run = broken
        await asyncio.wait_for(core.run(), 10)
        assert core.failed
    asyncio.run(go())


def test_lost_panel_event_is_recovered():
    from nrote_core.esp import EspAdapter
    got = []
    e = EspAdapter(C.load(YAML), TagDB(), on_button=lambda n, p: got.append(n) if p else None)
    cnt = lambda n: [0, n, 0, 0, 0, 0, 0, 0]  # noqa: E731 – DI2 = stop
    e._on_telem({"di_count": cnt(7)})
    assert got == []
    e._on_di({"pressed": 2, "di_count": cnt(8)})
    e._on_telem({"di_count": cnt(8)})
    assert got == ["stop"]                       # normální stisk jen jednou
    e._on_telem({"di_count": cnt(9)})            # událost se ztratila
    assert got == ["stop"] * 2
    e._on_di({"pressed": 2, "di_count": cnt(9)})  # jen se zpozdila
    assert got == ["stop"] * 2
    e._on_telem({"di_count": cnt(0)})            # restart desky
    assert got == ["stop"] * 2


def test_slow_client_gets_full_state():
    async def go():
        t = TagDB()
        q = t.queue()
        for i in range(1500):
            t.update({"a": i, f"k{i % 7}": i})
        seen = {}
        while not q.empty():
            seen.update(q.get_nowait())
        assert seen == t.values
    asyncio.run(go())


# ------------------------------------------------------------------ CAN moduly
class Bench:
    """CanMaster + Logic bez sběrnice: rámce se vkládají přímo, příkazy a vstupy se zapisují."""

    def __init__(self):
        cfg = C.load(YAML)
        cfg["hmi"]["require_login"] = False
        self.cmds, self.inp, self.ok = [], {}, {}
        tags = TagDB()
        tags.update({"plc.alive": True})
        self.can = CanMaster(cfg, tags, interface="virtual", channel="faults")
        self.logic = Logic(cfg, tags, self, self.can)
        self.can.on_input, self.can.on_touch = self.logic.can_input, self.logic.can_touch
        self.can.on_link = self.logic.can_link

    def command(self, name, arg=0):
        self.cmds.append(name)
        return asyncio.get_running_loop().create_future()

    def set_input(self, i, v):
        self.inp[i] = v

    def set_input_ok(self, i, ok):
        self.ok[i] = ok
        if not ok:
            self.inp[i] = False

    def rx(self, cob, *d):
        self.can._rx(can.Message(arbitration_id=cob, data=bytes(d), is_extended_id=False))

    def run(self, scenario):
        async def go():
            w = asyncio.create_task(self.can._watch())
            try:
                await scenario()
            finally:
                w.cancel()
        asyncio.run(go())


HB, BTN = 0x728, 0x1A8          # tlačítkový modul, uzel 40; vstup 4 = plc_input 0
THB, TCH = 0x73C, 0x1BC         # CAN-TOUCH, uzel 60


def test_maintained_input_passed_at_start():
    b = Bench()

    async def s():
        b.rx(HB, 5)
        b.rx(BTN, 8, 0, 0, 0, 0, 0)
        assert b.inp[0] is True and b.ok[0] is True and b.cmds == []
    b.run(s)


def test_input_released_when_module_lost():
    b = Bench()

    async def s():
        b.rx(HB, 5)
        b.rx(BTN, 8, 0, 0, 0, 1, 0)
        assert b.inp[0] is True
        await asyncio.sleep(1.0)
        assert b.inp[0] is False and b.ok[0] is False
        b.rx(BTN, 8, 0, 0, 0, 1, 0)         # modul je zpět a vstup stále drží
        b.rx(HB, 5)
        assert b.inp[0] is True and b.ok[0] is True
        b.can._all_lost()                   # zmizí celé rozhraní CAN
        assert b.inp[0] is False and b.ok[0] is False
    b.run(s)


def test_press_on_disconnected_module_ignored():
    b = Bench()

    async def s():
        b.rx(HB, 5)
        b.rx(BTN, 0, 0, 0, 0, 0, 0)
        await asyncio.sleep(1.0)
        b.rx(BTN, 0, 1, 0, 0, 0, 0)         # START stisknutý během odpojení
        b.rx(HB, 5)
        await asyncio.sleep(0.2)
        assert b.cmds == []
        b.rx(BTN, 1, 2, 0, 0, 0, 0)         # nový stisk
        assert b.cmds == ["start"]
    b.run(s)


def test_touch_restart_is_not_a_tap():
    b = Bench()

    async def s():
        b.rx(THB, 5)
        b.rx(TCH, 255, 255, 0, 0, 5)
        b.rx(THB, 0)                        # boot-up, čítače modulu začínají od nuly
        b.rx(TCH, 255, 255, 0, 0, 0)
        assert b.cmds == []
        b.rx(TCH, 255, 255, 0, 0, 1)
        assert b.cmds == ["ack"]
    b.run(s)


# ------------------------------------------------------------------ uživatelé
def test_no_demo_users_on_real_terminal(tmp_path):
    d = str(tmp_path)
    assert Users(d).users == []
    assert len(Users(d, demo=True).users) == 6
    Users(d).save(DEMO_USERS + [{"id": "x", "name": "Skutečný", "lvl": 1, "card": "01020304"}])   # dřívější instalace
    u = Users(d)
    assert [x["name"] for x in u.users] == ["Skutečný"]
    assert u.by_card("04:55:B0:3D") is None


def test_cards_with_same_low_bytes(tmp_path):
    from nrote_core.rfid import same_card
    assert not same_card("04A37F21", "99A37F21")
    assert same_card("04A37F21", str(0xA37F21).zfill(10)) and same_card("A37F21", "04:A3:7F:21")
    u = Users(str(tmp_path))
    u.save([{"id": "a", "name": "A", "card": "04A37F21"}, {"id": "b", "name": "B", "card": "99A37F21"}])
    assert u.by_card("99A37F21")["id"] == "b"
    assert u.by_card(str(0xA37F21).zfill(10)) is None      # zkrácené číslo sedí na obě karty


def test_users_restored_from_backup(tmp_path):
    Users(str(tmp_path)).save([{"id": "a", "name": "A", "lvl": 3, "card": "01020304"}])
    (tmp_path / "users.json").write_text("", encoding="utf-8")       # výpadek napájení při zápisu
    assert Users(str(tmp_path)).users[0]["name"] == "A"


def test_broken_users_file_is_kept(tmp_path):
    (tmp_path / "users.json").write_text("{", encoding="utf-8")
    assert Users(str(tmp_path)).users == []
    assert (tmp_path / "users.json.bad").read_text(encoding="utf-8") == "{"


def test_add_user_cli(tmp_path):
    p = tmp_path / "m.yaml"
    p.write_text(open(YAML, encoding="utf-8").read().replace("/var/lib/nrote", str(tmp_path)), encoding="utf-8")
    args = ["add-user", str(p), "--name", "Jan", "--card", "0A0B0C0D"]
    assert main(args) == 0 and main(args) == 2           # stejná karta podruhé ne
    assert Users(str(tmp_path)).by_card("0A:0B:0C:0D")["lvl"] == 3


# ------------------------------------------------------------------ displej
def test_display_covers_and_stops_without_service(tmp_path):
    """Po pádu služby displej nesmí ukazovat běžící stroj ani nic spustit."""
    pw = pytest.importorskip("playwright.async_api")
    from nrote_core.__main__ import Core
    from nrote_core.web import Web

    async def go():
        cfg = C.load(YAML)
        cfg["hmi"].update(http_port=18790, data_dir=str(tmp_path))
        core = Core(cfg, sim=False, panel=False, rfid=False)
        core.tags.update({"plc.alive": True, "plc.connected": True, "plc.StateName": "run", "plc.Step": 2})
        runner = await Web(core).start("127.0.0.1", 18790)
        async with pw.async_playwright() as p:
            exe = os.environ.get("NROTE_CHROMIUM")
            b = await p.chromium.launch(executable_path=exe)
            page = await b.new_page(viewport={"width": 1280, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto("http://127.0.0.1:18790/?kiosk=1")
            await page.wait_for_function("NR.live && HMI.S.state === 'run'")
            assert not await page.is_visible("#nr-offline")
            await page.evaluate("HMI.act('nav','users')")      # prázdný seznam uživatelů nesmí shodit obrazovku
            await page.wait_for_timeout(1300)
            assert await page.evaluate("HMI.USERS.length") == 0
            assert not (tmp_path / "users.json").exists()
            await runner.cleanup()
            await page.wait_for_selector("#nr-offline", state="visible", timeout=5000)
            before = await page.evaluate("[HMI.S.step, HMI.S.ok]")
            await page.evaluate("HMI.S.user = {id:'x',name:'x',role:'Údržba',lvl:3}; document.querySelector('#bStart').click()")
            await page.wait_for_timeout(1500)
            assert await page.evaluate("HMI.S.state") == "stop"
            assert await page.evaluate("[HMI.S.step, HMI.S.ok]") == before
            assert errors == []
            await b.close()
    asyncio.run(go())
