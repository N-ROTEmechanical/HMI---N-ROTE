"""nrote-core – služba reTerminalu N-ROTE.

  python -m nrote_core run machines/JS-240/machine.yaml          provoz (PLC, can0, panel USB)
  python -m nrote_core run machines/JS-240/machine.yaml --sim    simulované PLC a CAN moduly
  python -m nrote_core check machines/JS-240/machine.yaml        kontrola konfigurace
  python -m nrote_core gen-plc machines/JS-240/machine.yaml      SCL zdroje pro TIA Portal
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import socket
import sys
import time

from . import config as C
from .canbus import CanMaster, SimModules
from .dblayout import IF_VERSION, build, gen_scl, offsets_table
from .esp import EspAdapter, NoPanel
from .logic import Logic
from .plc import PlcAdapter, SimPlc
from .rfid import RfidReader, Users, card_forms
from .tags import TagDB
from .web import Web

log = logging.getLogger("nrote.core")
REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))


def sd_notify(msg: str):
    """Zpráva pro systemd (Type=notify). Mimo systemd nic nedělá."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect("\0" + addr[1:] if addr[0] == "@" else addr)
            s.send(msg.encode())
    except OSError as e:
        log.warning("sd_notify: %s", e)


class Core:
    def __init__(self, cfg, sim=False, panel=True, hmi_path=None, sim_port=10102, rfid=True):
        self.cfg = cfg
        self.tags = TagDB()
        self.hmi_path = hmi_path or cfg["hmi"].get("index") or os.path.join(REPO, "index.html")
        self.sim = None
        self.sim_can = None
        sim_plc = sim or cfg["plc"]["driver"] == "sim"
        if sim_plc:
            self.sim = SimPlc(cfg, port=sim_port)
            self.plc = PlcAdapter(cfg, self.tags, host="127.0.0.1", port=sim_port)
        else:
            self.plc = PlcAdapter(cfg, self.tags)
        self.esp = EspAdapter(cfg, self.tags) if panel and cfg["panel"]["driver"] == "esp" else NoPanel(cfg, self.tags)
        self.can = None
        if cfg["can"]["modules"]:
            if sim:
                self.sim_can = SimModules(cfg, on_change=self._sim_dirty)
                self.can = CanMaster(cfg, self.tags, interface="virtual", channel=self.sim_can.channel)
            else:
                self.can = CanMaster(cfg, self.tags)
        self.logic = Logic(cfg, self.tags, self.plc, self.can, self.esp)
        self.failed = False
        self.data_dir = self._data_dir(cfg["hmi"]["data_dir"])
        self.users = Users(self.data_dir, cfg.get("users"), demo=bool(sim))
        self.logic.users = self.users
        self.rfid = RfidReader(cfg, self.logic.rfid_card) if rfid else None
        self.esp.on_button = self.logic.panel_button
        if self.can:
            self.can.on_input = self.logic.can_input
            self.can.on_touch = self.logic.can_touch
            self.can.on_link = self.logic.can_link
        self.tags.update({"core.sim": bool(sim), "machine": cfg.get("machine", {})})

    def _sim_dirty(self):
        self._sim_changed = True

    async def _sim_publish(self):
        """Stav simulovaných modulů pro stránku /sim (tag sim.can)."""
        while True:
            self.tags.update({"sim.can": self.sim_can.snapshot()})
            await asyncio.sleep(0.1)

    @staticmethod
    def _data_dir(d):
        try:
            os.makedirs(d, exist_ok=True)
            if os.access(d, os.W_OK):
                return d
        except OSError:
            pass
        alt = os.path.join(REPO, "reterminal", ".data")
        os.makedirs(alt, exist_ok=True)
        log.info("data_dir %s není zapisovatelný, používám %s", d, alt)
        return alt

    async def can_action(self, m, reply):
        """Uvádění CAN modulů do provozu ze servisní stránky."""
        if not self.can:
            raise RuntimeError("stroj nemá CAN moduly")
        a = m.get("action")
        if a == "commission":
            res = await self.can.commission_new(progress=lambda it: reply({"t": "can", "progress": it}))
            reply({"t": "can", "done": "commission", "result": res})
        elif a == "identify":
            await self.can.identify(int(m["node"]), int(m.get("seconds", 10)))
        elif a == "configure":
            nodes = [int(m["node"])] if m.get("node") else [n for n in self.can.mods if self.can.state[n]["online"]]
            res = [await self.can.configure(n, self.cfg) for n in nodes]
            reply({"t": "can", "done": "configure", "result": res})
        elif a == "readdress":
            res = await self.can.readdress(int(m["old"]), int(m["new"]))
            reply({"t": "can", "done": "readdress", "result": res})
        elif a == "identity":
            ident = await self.can.read_identity(int(m["node"]))
            reply({"t": "can", "done": "identity", "node": int(m["node"]),
                   "result": {"vendor": f"0x{ident[0]:08X}", "product": ident[1],
                              "revision": f"{ident[2] >> 16}.{ident[2] & 0xFFFF}", "serial": f"{ident[3]:08X}"}})
        else:
            raise ValueError(f"neznámá akce {a}")

    async def sim_action(self, m):
        a = m.get("action")
        if a == "total_stop":
            self.sim.set_total_stop(bool(m.get("on")))
        elif a == "fault":
            self.sim.alarm(m["code"], bool(m.get("on", True)))
        elif a == "random_faults":
            self.sim.random_faults = bool(m.get("on"))
        elif a == "press" and self.sim_can:
            self.sim_can.press(int(m.get("node") or 0), int(m["input"]), bool(m.get("down", True)), uid=m.get("uid"))
        elif a == "can_add" and self.sim_can:
            node = m.get("node")
            self.sim_can.add(m["type"], int(node) if node not in (None, "") else None, m.get("params") or {})
        elif a == "can_remove" and self.sim_can:
            self.sim_can.remove(int(m["uid"]))
        elif a == "can_online" and self.sim_can:
            self.sim_can.set_online(int(m["uid"]), bool(m.get("on")))
        elif a == "touch" and self.sim_can:
            ang = m.get("angle")
            self.sim_can.touch(int(m["uid"]), None if ang is None else float(ang), bool(m.get("center")))
        elif a == "rfid":
            self.logic.rfid_card(str(m["card"]))
        elif a == "panel_button":
            self.logic.panel_button(m["name"], bool(m.get("down", True)))

    async def _watchdog(self):
        """Hlásí systemd, že služba žije. Jen dokud běží i smyčka logiky, ne samotný proces."""
        sd_notify("READY=1")
        while True:
            if time.monotonic() - self.logic.beat < 3:
                sd_notify("WATCHDOG=1")
            await asyncio.sleep(1)

    async def run(self):
        tasks = []
        if self.sim:
            self.sim.start()
            tasks.append(asyncio.create_task(self.sim.run()))
        if self.sim_can:
            tasks.append(asyncio.create_task(self.sim_can.run()))
            tasks.append(asyncio.create_task(self._sim_publish()))
            await asyncio.sleep(0.05)
        tasks += [asyncio.create_task(self.plc.run()), asyncio.create_task(self.esp.run()),
                  asyncio.create_task(self.logic.run())]
        if self.can:
            tasks.append(asyncio.create_task(self.can.run()))
        if self.rfid:
            tasks.append(asyncio.create_task(self.rfid.run(self.tags)))
        h = self.cfg["hmi"]
        runner = await Web(self).start(h["bind"], h["http_port"])
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for s in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(s, stop.set)
            except NotImplementedError:
                pass
        beat = asyncio.create_task(self._watchdog())
        done, _ = await asyncio.wait([asyncio.create_task(stop.wait()), *tasks], return_when=asyncio.FIRST_COMPLETED)
        self.failed = not stop.is_set()
        if self.failed:             # některá část skončila: raději celý restart než služba bez funkce
            for t in done:
                log.critical("část služby skončila: %s", t.get_coro().__qualname__,
                             exc_info=t.exception() if not t.cancelled() else None)
        beat.cancel()
        log.info("ukončuji")
        self.plc.stop()
        self.esp.stop()
        for t in tasks:
            t.cancel()
        await runner.cleanup()
        if self.sim:
            self.sim.stop()


def cmd_gen_plc(cfg, out):
    files = gen_scl(cfg)
    lay = files.pop("layout")
    os.makedirs(out, exist_ok=True)
    for name, text in files.items():
        with open(os.path.join(out, name), "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(text)
    m = cfg.get("machine", {})
    al = "\n".join(f"| Alarm[{a['index']}] | {a['code']} | {a['kind']} | {a['text']} |" for a in cfg["alarms"])
    wa = "\n".join(f"| Warning[{a['index']}] | {a['code']} | warning | {a['text']} |" for a in cfg["warnings"])
    ac = "\n".join(f"| Actuator[{a['index']}] | {a['id']} | {a['type']} | {a['name']} | "
                   + ", ".join(f"Sensor[{i}] = {s['id']} {s['text']}" for i, s in enumerate(a["sensors"])) + " |"
                   for a in cfg["actuators"])
    st = "\n".join(f"| {k} | {v} |" for k, v in C.STATES.items())
    readme = f"""# NR_HMI pro {m.get('type')} {m.get('serial', '')}

Vygenerováno z `machine.yaml` příkazem `python -m nrote_core gen-plc`. Neupravovat ručně.

- IfVersion **{IF_VERSION}**, LayoutHash **{lay.hash}** (16#{lay.hash:08X}), velikost DB **{lay.size} B**, číslo DB v HMI **{cfg['plc']['db']}**

## Import do TIA Portal

1. Projektová strom → External source files → Add new external file → vybrat `NR_HmiTypes.scl`, `NR_HMI_DB.scl`, `NR_HmiInterface.scl`.
2. Na každém souboru pravým tlačítkem „Generate blocks from source“ (v pořadí typy, DB, FB).
3. DB `NR_HMI`: ve vlastnostech nastavit číslo **{cfg['plc']['db']}** a zkontrolovat, že „Optimized block access“ je **vypnutý**.
4. CPU → Properties → Protection & Security → Connection mechanisms → zapnout **Permit access with PUT/GET communication from remote partner**.
5. V OB1 volat `"NR_HmiInterface_DB"(Hmi := "NR_HMI");` a výstupy CmdStart, CmdStop, … napojit na program stroje.
   Při `HmiOk = FALSE` vyvolat řízený STOP (dojetí cyklu). Bezpečnost řeší bezpečnostní karta, ne toto rozhraní.
6. Hodnoty `Header.IfVersion` a `Header.LayoutHash` jsou počáteční hodnoty v UDT – program je nesmí přepisovat.
   Když nesedí s HMI, nrote-core s PLC nekomunikuje a na servisní stránce ukáže proč.

## Stavy (Plc.State)

| Hodnota | Stav |
|---|---|
{st}

## Alarmy a varování

| Bit | Kód | Druh | Text |
|---|---|---|---|
{al}
{wa}

## Pohony

| Prvek | ID | Typ | Název | Čidla |
|---|---|---|---|---|
{ac}

## Adresy v DB (pro kontrolu s TIA, pole zkrácena na první prvek)

{offsets_table(lay)}
"""
    with open(os.path.join(out, "README.md"), "w", encoding="utf-8") as f:
        f.write(readme)
    print(f"SCL pro TIA zapsáno do {out} (DB {lay.size} B, LayoutHash {lay.hash})")


ROLES = {"Obsluha": 1, "Seřizovač": 2, "Údržba": 3}


def cmd_add_user(cfg, name, card, role):
    d = cfg["hmi"]["data_dir"]
    os.makedirs(d, exist_ok=True)
    users = Users(d, cfg.get("users"))
    if not card_forms(card):
        print(f"neplatné číslo karty: {card}", file=sys.stderr)
        return 2
    other = users.by_card(card)
    if other:
        print(f"karta už patří uživateli {other['name']}", file=sys.stderr)
        return 2
    users.save(users.users + [{"id": f"u{int(time.time() * 1000):x}", "name": name, "role": role,
                               "lvl": ROLES[role], "card": card}])
    st = os.stat(d)
    if os.geteuid() == 0:
        os.chown(users.path, st.st_uid, st.st_gid)      # služba běží pod uživatelem nrote
    print(f"Uživatel {name} ({role}) založen. Teď: sudo systemctl restart nrote-core")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nrote_core", description="Služba reTerminalu N-ROTE")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="spustit službu")
    r.add_argument("config")
    r.add_argument("--sim", action="store_true", help="simulované PLC a CAN moduly (bez HW)")
    r.add_argument("--no-panel", action="store_true", help="nepřipojovat ESP panel")
    r.add_argument("--no-rfid", action="store_true", help="nečíst USB RFID čtečku")
    r.add_argument("--hmi", help="cesta k index.html (výchozí: kořen repozitáře)")
    r.add_argument("--port", type=int, help="HTTP port (přepíše hmi.http_port)")
    r.add_argument("--bind", help="adresa HTTP serveru (přepíše hmi.bind)")
    r.add_argument("-v", "--verbose", action="store_true")
    c = sub.add_parser("check", help="zkontrolovat machine.yaml")
    c.add_argument("config")
    g = sub.add_parser("gen-plc", help="vygenerovat SCL zdroje pro TIA Portal")
    g.add_argument("config")
    g.add_argument("-o", "--out", help="výstupní složka (výchozí plc/generated/<typ>)")
    u = sub.add_parser("add-user", help="založit uživatele s kartou (první údržba na novém terminálu)")
    u.add_argument("config")
    u.add_argument("--name", required=True)
    u.add_argument("--card", required=True, help="číslo karty, jak ho ukáže displej po přiložení")
    u.add_argument("--role", choices=list(ROLES), default="Údržba")
    a = ap.parse_args(argv)

    try:
        cfg = C.load(a.config)
    except C.ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    if a.cmd == "check":
        _, _, lay = build(cfg)
        print(f"OK: {cfg['machine']['type']} – {len(cfg['actuators'])} pohonů, {len(cfg['alarms'])} alarmů, "
              f"{len(cfg['can']['modules'])} CAN modulů, DB {lay.size} B, LayoutHash {lay.hash}")
        return 0
    if a.cmd == "gen-plc":
        cmd_gen_plc(cfg, a.out or os.path.join(REPO, "plc", "generated", str(cfg["machine"]["type"])))
        return 0
    if a.cmd == "add-user":
        return cmd_add_user(cfg, a.name, a.card, a.role)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    for noisy in ("snap7", "can", "aiohttp.access"):
        if not a.verbose:
            logging.getLogger(noisy).setLevel(logging.WARNING)
    if a.port:
        cfg["hmi"]["http_port"] = a.port
    if a.bind:
        cfg["hmi"]["bind"] = a.bind
    core = Core(cfg, sim=a.sim, panel=not a.no_panel, hmi_path=a.hmi, rfid=not a.no_rfid)
    asyncio.run(core.run())
    return 1 if core.failed else 0


if __name__ == "__main__":
    sys.exit(main())
