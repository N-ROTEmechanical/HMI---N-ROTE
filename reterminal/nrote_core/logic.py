"""Logika HMI v nrote-core: stav PLC → světelné scény a kontrolky, tlačítka → příkazy do PLC."""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("nrote.logic")

# režimy kontrolek CAN-button: 0 vyp, 1 svítí, 2 bliká pomalu, 3 bliká rychle, 4 podle scény
PLC_LAMP = {0: 0, 1: 0, 2: 1, 3: 2, 4: 3}


class Logic:
    def __init__(self, cfg, tags, plc, can_master=None, esp=None):
        self.cfg = cfg
        self.tags = tags
        self.plc = plc
        self.can = can_master
        self.esp = esp
        self.user = None
        self.events: list[dict] = []
        self.listeners: list = []          # fn(event dict) – web posílá grafice
        tags.update({"hmi.user": None, "core.version": "0.1.0", "core.started": time.time()})

    # ------------------------------------------------------------------ příkazy
    def command(self, name: str, source: str, arg: int = 0):
        """Jednotné místo pro příkazy z tlačítek, panelu i grafiky."""
        if not self.tags.get("plc.alive"):
            return self._event("warn", f"{name.upper()} nelze – PLC nekomunikuje", source)
        if name == "start" and self.cfg["hmi"]["require_login"] and not self.user:
            return self._event("login", "Stroj nelze spustit bez přihlášení. Přiložte kartu ke čtečce RFID.", source)
        fut = self.plc.command(name, arg)
        fut.add_done_callback(lambda f: self._result(name, source, f.result()))
        return None

    def _result(self, name, source, res):
        status, code = res
        if status == "ok":
            self._event("cmd", f"{name}", source, ok=True)
        elif status == "rejected":
            self._event("warn", f"PLC odmítlo {name.upper()} (kód {code})", source, code=code)
        else:
            self._event("warn", f"{name.upper()}: PLC nepotvrdilo ({status})", source)

    def _event(self, kind, text, source, **kw):
        ev = {"kind": kind, "text": text, "source": source, "t": time.time(), **kw}
        self.events = (self.events + [ev])[-100:]
        for fn in list(self.listeners):
            fn(ev)
        if kind == "warn":
            log.info("%s (%s)", text, source)
        return ev

    def set_user(self, user: dict | None):
        self.user = user or None
        self.tags.update({"hmi.user": self.user})
        if self.user:
            self.plc.set_user(int(self.user.get("id_num") or 0), int(self.user.get("level") or 0))
        else:
            self.plc.set_user(0, 0)

    # ------------------------------------------------------------------ vstupy
    def panel_button(self, name: str, pressed: bool):
        """Tlačítko panelu pod displejem (ESP). F1–F4 obsluhuje grafika (popisky podle obrazovky)."""
        self.tags.update({f"panel.btn.{name}": pressed})
        if pressed and name in ("start", "stop", "ack", "tstop"):
            self.command(name, "panel")

    def can_input(self, mod, inp, state, edge, held):
        for m in mod.get("inputs", []) or []:
            if m.get("in") != inp:
                continue
            if edge and m.get("cmd"):
                self.command(m["cmd"], f"can.{mod['role']}")
            if not edge and "plc_input" in m:
                self.plc.set_input(m["plc_input"], bool(state))

    # ------------------------------------------------------------------ výstupy
    def scene(self) -> int:
        ls = self.cfg["lights"]
        if not self.tags.get("plc.alive"):
            return ls["no_comm_scene"]
        name = self.tags.get("plc.StateName", "init")
        if name == "run" and self.tags.get("plc.StopRequested"):
            name = "stopping"
        sc = ls["state_scene"].get(name, ls["no_comm_scene"])
        if self.tags.get("plc.warnings") and name in ("run", "ready"):
            sc = ls["warning_scene"]
        return sc

    def lamp(self, source: str) -> int:
        alive = self.tags.get("plc.alive")
        st = self.tags.get("plc.StateName") if alive else None
        if source == "on":
            return 1
        if source == "off" or not alive:
            return 0
        if source == "scene":
            return 4
        if source == "start":
            return 1 if st == "run" and not self.tags.get("plc.StopRequested") else 2 if st == "ready" else 0
        if source == "stop":
            return 2 if st == "run" and self.tags.get("plc.StopRequested") else 1 if st in ("stopped", "ready") else 0
        if source == "ack":
            return 2 if self.tags.get("plc.alarms") or self.tags.get("plc.warnings") else 0
        if source.startswith("plc:"):
            lamps = self.tags.get("plc.Lamp") or []
            i = int(source[4:])
            return PLC_LAMP.get(lamps[i], 0) if i < len(lamps) else 0
        return 0

    async def run(self):
        """Každých 100 ms přepočítá scény a kontrolky a pošle je modulům (posílají se jen změny)."""
        while True:
            if self.can:
                sc = self.scene()
                br = self.cfg["lights"]["brightness"]
                for m in self.cfg["can"]["modules"]:
                    if m["type"] in ("light", "touch"):
                        self.can.set_scene(m["node"], sc, br)
                    elif m["type"] == "button":
                        modes = [0, 0, 0, 0]
                        for lp in m.get("lamps", []) or []:
                            if 1 <= lp.get("out", 0) <= 4:
                                modes[lp["out"] - 1] = self.lamp(str(lp.get("source", "off")))
                        self.can.set_lamps(m["node"], modes)
                self.tags.update({"hmi.scene": sc})
            await asyncio.sleep(0.1)
