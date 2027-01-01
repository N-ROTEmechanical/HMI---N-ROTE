"""Logika HMI v nrote-core: stav PLC → světelné scény a kontrolky, tlačítka → příkazy do PLC."""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("nrote.logic")

# režimy kontrolek CAN-button: 0 vyp, 1 svítí, 2 bliká pomalu, 3 bliká rychle, 4 dýchá
# Bez přihlášení jde vždy jen zastavit a kvitovat; vše ostatní může způsobit pohyb.
NO_LOGIN = ("stop", "tstop", "ack")
PLC_LAMP = {0: 0, 1: 0, 2: 1, 3: 2, 4: 3, 5: 4}


def user_num(s: str) -> int:
    """Číselné ID uživatele pro PLC (stejný výpočet jako v nrote-live.js)."""
    h = 0
    for ch in str(s):
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    if h >= 0x80000000:
        h -= 0x100000000
    return abs(h) % 2000000000


class Logic:
    def __init__(self, cfg, tags, plc, can_master=None, esp=None):
        self.cfg = cfg
        self.tags = tags
        self.plc = plc
        self.can = can_master
        self.esp = esp
        self.user = None
        self.beat = time.monotonic()       # živost smyčky run() pro watchdog
        self.events: list[dict] = []
        self.listeners: list = []          # fn(event dict) – web posílá grafice
        self.users = None                  # rfid.Users
        self.assign_mode = False           # další karta se přiřadí uživateli (obrazovka Uživatelé)
        self.touch_state: dict = {}
        tags.update({"hmi.user": None, "core.version": "0.1.0", "core.started": time.time()})

    # ------------------------------------------------------------------ příkazy
    def command(self, name: str, source: str, arg: int = 0):
        """Jednotné místo pro příkazy z tlačítek, panelu i grafiky."""
        if not self.tags.get("plc.alive"):
            return self._event("warn", f"{name.upper()} nelze – PLC nekomunikuje", source)
        if name not in NO_LOGIN and not self.allowed(1):
            text = ("Stroj nelze spustit bez přihlášení." if name == "start" else
                    f"{name.upper()} nelze bez přihlášení.") + " Přiložte kartu ke čtečce RFID."
            return self._event("login", text, source)
        who = (self.user or {}).get("name", "nepřihlášen")
        log.info("povel %s (%s, %s)", name, source, who)
        fut = self.plc.command(name, arg)
        fut.add_done_callback(lambda f: self._result(name, source, f.result()))
        return None

    def allowed(self, level: int) -> bool:
        """Má přihlášený uživatel aspoň danou úroveň? (1 obsluha, 2 seřizovač, 3 údržba)"""
        if not self.cfg["hmi"]["require_login"]:
            return True
        return bool(self.user) and int(self.user.get("level") or 0) >= level

    def _result(self, name, source, res):
        status, code = res
        log.info("povel %s: %s %s", name, status, "" if code is None else code)
        if status == "ok":
            self._event("cmd", f"{name}", source, ok=True)
        elif status == "rejected":
            self._event("warn", f"PLC odmítlo {name.upper()} (kód {code})", source, code=code)
        else:
            why = {"expired": "neprovedeno, PLC včas nepřevzalo příkaz – stiskněte znovu",
                   "offline": "neprovedeno, PLC nekomunikuje", "cancelled": "zrušeno povelem STOP",
                   "timeout": "PLC příkaz nepotvrdilo"}.get(status, status)
            self._event("warn", f"{name.upper()}: {why}", source)

    def _event(self, kind, text, source, **kw):
        ev = {"kind": kind, "text": text, "source": source, "t": time.time(), **kw}
        self.events = (self.events + [ev])[-100:]
        for fn in list(self.listeners):
            fn(ev)
        if kind == "warn":
            log.info("%s (%s)", text, source)
        return ev

    # ------------------------------------------------------------------ RFID
    def rfid_card(self, card: str):
        """Přiložená karta: přihlásí, odhlásí (stejná karta) nebo ohlásí neznámou kartu."""
        card = card.strip()
        self.tags.update({"rfid.last": {"card": card, "t": time.time()}})
        if self.assign_mode:
            self.assign_mode = False
            return self._event("rfid", f"Karta {card} načtena k přiřazení", "rfid", action="assign", card=card)
        u = self.users.by_card(card) if self.users else None
        if not u:
            return self._event("rfid", f"Neznámá karta {card}", "rfid", action="unknown", card=card)
        if u.get("off"):
            return self._event("rfid", f"Uživatel {u['name']} je deaktivován", "rfid", action="denied", card=card)
        if self.user and self.user.get("id") == u.get("id"):
            self.set_user(None)
            return self._event("rfid", f"Odhlášen: {u['name']}", "rfid", action="logout", user_id=u["id"])
        self.set_user({"id": u["id"], "id_num": user_num(u.get("card") or u["id"]), "name": u["name"],
                       "role": u.get("role"), "level": int(u.get("lvl") or 0)})
        return self._event("rfid", f"Přihlášen: {u['name']} ({u.get('role', '')})", "rfid", action="login", user_id=u["id"])

    def set_user(self, user: dict | None):
        if (user or {}).get("id") != (self.user or {}).get("id"):
            log.info("přihlášen: %s", user.get("name") if user else "nikdo")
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

    def can_link(self, mod, ok: bool):
        """Modul začal posílat data (ok) nebo přestal / restartoval: jeho vstupy v PLC vypnout a zneplatnit."""
        idx = [m["plc_input"] for m in mod.get("inputs", []) or [] if "plc_input" in m]
        idx += [a["plc_input"] for a in (mod.get("gestures") or {}).values() if isinstance(a, dict) and "plc_input" in a]
        for i in idx:
            self.plc.set_input_ok(int(i), ok)
        if not ok:
            self.touch_state.pop(mod["role"], None)      # ťuknutí a kroky z doby výpadku se nepočítají

    # ------------------------------------------------------------------ CAN-TOUCH: gesta
    def can_touch(self, mod, t):
        """Vyhodnotí gesta jednoho touch modulu podle mod['gestures'] z machine.yaml.

        Gesta: tap (ťuknutí na střed), hold (střed držený ≥ hold_ms), touch (prstenec drží – úroveň),
        rotate_cw / rotate_ccw (každý krok otočení), sector_<n> (dotyk prstence ve výseči n z `sectors`)."""
        role = mod["role"]
        st = self.touch_state.setdefault(role, {"taps": None, "steps": None, "center_t": None, "held": False,
                                                 "ring": False})
        g = mod.get("gestures") or {}
        now = time.monotonic()
        if st["taps"] is not None and t["taps"] != st["taps"]:
            self._gesture(mod, "tap", g)
        st["taps"] = t["taps"]
        if st["steps"] is not None:
            k = ((t["steps"] - st["steps"] + 128) % 256) - 128
            for _ in range(min(abs(k), 20)):
                self._gesture(mod, "rotate_cw" if k > 0 else "rotate_ccw", g)
        st["steps"] = t["steps"]
        if t["center"]:
            if st["center_t"] is None:
                st["center_t"], st["held"] = now, False
            elif not st["held"] and now - st["center_t"] >= int(mod.get("hold_ms", 800)) / 1000:
                st["held"] = True
                self._gesture(mod, "hold", g)
        else:
            st["center_t"] = None
        if t["ring"] and not st["ring"] and t["angle"] is not None:
            n = int(mod.get("sectors", 4))
            sec = int(((t["angle"] + 180 / n) % 360) // (360 / n)) + 1     # výseč 1 = nahoře (12 h), po směru hodin
            self._gesture(mod, f"sector_{sec}", g)
        if t["ring"] != st["ring"] and "touch" in g:
            a = g["touch"]
            if "plc_input" in a:
                self.plc.set_input(int(a["plc_input"]), t["ring"])
        st["ring"] = t["ring"]

    def _gesture(self, mod, name, g):
        self.tags.update({f"can.{mod['role']}.gesture": {"name": name, "t": time.time()}})
        a = g.get(name)
        if not a:
            return
        if a.get("cmd"):
            self.command(a["cmd"], f"touch.{mod['role']}")
        if "plc_input" in a:
            idx = int(a["plc_input"])
            self.plc.set_input(idx, True)
            asyncio.get_event_loop().call_later(0.3, self.plc.set_input, idx, False)   # impulz 300 ms
        if a.get("hmi"):
            self._event("gesture", a["hmi"], f"touch.{mod['role']}", action=a["hmi"], gesture=name)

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

    def module_scene(self, m, state_scene):
        """Scéna modulu: led: state (podle stavu stroje), plc:<i> (PLC vybírá scénu v Plc.Lamp[i], 0 = podle stavu)
        nebo číslo scény (pevně)."""
        src = str(m.get("led", "state"))
        if src.startswith("plc:") and self.tags.get("plc.alive"):
            lamps = self.tags.get("plc.Lamp") or []
            i = int(src[4:])
            if i < len(lamps) and lamps[i]:
                return int(lamps[i])
        elif src.isdigit():
            return int(src) if self.tags.get("plc.alive") else state_scene
        return state_scene

    def lamp(self, source: str) -> int:
        alive = self.tags.get("plc.alive")
        st = self.tags.get("plc.StateName") if alive else None
        if source == "on":
            return 1
        if source == "off" or not alive:
            return 0
        if source == "breathe":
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
            self.beat = time.monotonic()
            if self.can:
                sc = self.scene()
                br = self.cfg["lights"]["brightness"]
                for m in self.cfg["can"]["modules"]:
                    if m["type"] in ("light", "touch"):
                        self.can.set_scene(m["node"], self.module_scene(m, sc), br)
                    elif m["type"] == "button":
                        modes = [0, 0, 0, 0]
                        for lp in m.get("lamps", []) or []:
                            if 1 <= lp.get("out", 0) <= 4:
                                modes[lp["out"] - 1] = self.lamp(str(lp.get("source", "off")))
                        self.can.set_lamps(m["node"], modes)
                self.tags.update({"hmi.scene": sc})
            await asyncio.sleep(0.1)
