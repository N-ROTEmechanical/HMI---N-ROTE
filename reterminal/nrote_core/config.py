"""Načtení a kontrola machine.yaml (jediný zdroj pravdy stroje)."""
from __future__ import annotations

import copy
import os
import re

import yaml

ACT_TYPES = {"cylinder": 1, "motor": 2, "axis": 3, "rotary": 4}
MOD_TYPES = {"light": (10, 39), "button": (40, 59), "touch": (60, 79)}
COMMANDS = {
    "start": 1, "stop": 2, "ack": 3, "tstop": 4, "home": 5, "single": 6,
    "f1": 11, "f2": 12, "f3": 13, "f4": 14,
    "recipe": 20, "speed": 21,
}
STATES = {
    0: "init", 1: "stopped", 2: "ready", 3: "run", 4: "stopping", 5: "material",
    6: "error", 7: "tstop", 8: "total_stop", 9: "manual", 10: "homing",
}
STATE_IDS = {v: k for k, v in STATES.items()}

DEFAULTS = {
    "plc": {"driver": "s7", "ip": "192.168.0.1", "rack": 0, "slot": 1, "db": 100, "poll_ms": 100,
            "life_timeout_ms": 1000, "port": 102},
    "interface": {"alarms": 64, "warnings": 32, "inputs": 32, "lamps": 8, "recipe_params": 16,
                  "actuator_sensors": 8},
    "can": {"interface": "can0", "bitrate": 500000, "heartbeat_ms": 250, "sync_ms": 100,
            "node_timeout_ms": 750, "modules": []},
    "lights": {"state_scene": {}, "warning_scene": 5, "no_comm_scene": 11, "brightness": 255, "scenes": {}},
    "rfid": {"device": "auto", "match": ""},
    "panel": {"driver": "esp", "port": "auto", "baud": 115200,
              "buttons": ["start", "stop", "ack", "f1", "f2", "f3", "f4", "tstop"]},
    "hmi": {"require_login": True, "http_port": 8766, "bind": "127.0.0.1", "data_dir": "/var/lib/nrote"},
    "users": [],
    "steps": [], "actuators": [], "alarms": [], "warnings": [], "recipes": {"params": []},
}
ANIM = {"off": 0, "on": 1, "breathe": 2, "blink": 3, "chase": 4, "alternate": 5}
# Výchozí vzhled scén (barva 0xRRGGBBWW). Barvy podle konvence N-ROTE: zelená chod, modrá materiál,
# žlutá neblokační chyba, červená blokační chyba, bílá výchozí poloha / stop.
DEFAULT_LOOK = {
    0: {"color": "#00000000", "anim": "off"},
    1: {"color": "#00FF0000", "anim": "on"},
    2: {"color": "#00FF0000", "anim": "breathe", "period": 4000},
    3: {"color": "#00FF0000", "anim": "blink", "period": 1500, "param": 50},
    4: {"color": "#0060FF00", "anim": "breathe", "period": 2500},
    5: {"color": "#FFC00000", "anim": "blink", "period": 1500, "param": 50},
    6: {"color": "#FF000000", "anim": "blink", "period": 1000, "param": 50},
    7: {"color": "#FF000000", "anim": "on"},
    8: {"color": "#FF000000", "anim": "breathe", "period": 1200},
    9: {"color": "#000000FF", "anim": "chase", "period": 1500, "param": 6},
    10: {"color": "#000000FF", "anim": "on"},
    11: {"color": "#000000FF", "anim": "blink", "period": 2000, "param": 20},
    12: {"color": "#C000FF00", "color2": "#000000FF", "anim": "alternate", "period": 400},
}
DEFAULT_SCENES = {"init": 11, "stopped": 10, "ready": 1, "run": 2, "stopping": 3, "material": 4,
                  "error": 6, "tstop": 7, "total_stop": 8, "manual": 10, "homing": 9}


class ConfigError(ValueError):
    pass


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _sensor(s):
    if isinstance(s, dict):
        return {"id": str(s["id"]), "text": str(s.get("text", ""))}
    parts = str(s).split(" ", 1)
    return {"id": parts[0], "text": parts[1] if len(parts) > 1 else ""}


def _color(c) -> int:
    """'#RRGGBBWW', '#RRGGBB', 0x… nebo číslo → u32 0xRRGGBBWW."""
    if isinstance(c, int):
        return c & 0xFFFFFFFF
    h = str(c).strip().lstrip("#")
    if h.lower().startswith("0x"):
        return int(h, 16) & 0xFFFFFFFF
    if len(h) == 6:
        h += "00"
    if len(h) != 8:
        raise ValueError(f"barva {c}")
    return int(h, 16)


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = _merge(DEFAULTS, raw)
    cfg["_path"] = os.path.abspath(path)
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    err = []
    m = cfg.get("machine") or {}
    if not m.get("type"):
        err.append("machine.type chybí")
    itf = cfg["interface"]
    for k in ("alarms", "warnings", "inputs", "lamps", "recipe_params", "actuator_sensors"):
        if not isinstance(itf[k], int) or itf[k] < 1:
            err.append(f"interface.{k} musí být kladné celé číslo")
    if itf["actuator_sensors"] > 16:
        err.append("interface.actuator_sensors nejvýš 16")

    def check_bits(lst, size, name):
        seen = set()
        for a in lst:
            i = a.get("index")
            if not isinstance(i, int) or not 0 <= i < size:
                err.append(f"{name} {a.get('code')}: index {i} mimo 0..{size - 1}")
            if i in seen:
                err.append(f"{name}: index {i} je dvakrát")
            seen.add(i)
            if not a.get("code"):
                err.append(f"{name} index {i}: chybí code")
            if isinstance(a.get("help"), str):
                a["help"] = [a["help"]]
            a.setdefault("help", [])
            a.setdefault("text", a.get("code", ""))

    check_bits(cfg["alarms"], itf["alarms"], "alarms")
    check_bits(cfg["warnings"], itf["warnings"], "warnings")
    for a in cfg["alarms"]:
        a.setdefault("kind", "error")
        if a["kind"] not in ("error", "material", "info"):
            err.append(f"alarm {a['code']}: kind musí být error|material|info")
    for w in cfg["warnings"]:
        w["kind"] = "warning"

    for i, a in enumerate(cfg["actuators"]):
        if a.get("type") not in ACT_TYPES:
            err.append(f"actuators[{i}] {a.get('id')}: neznámý typ {a.get('type')}")
        a["sensors"] = [_sensor(s) for s in a.get("sensors", [])]
        if len(a["sensors"]) > itf["actuator_sensors"]:
            err.append(f"actuators {a.get('id')}: víc čidel než interface.actuator_sensors")
        a["index"] = i
    if len(cfg["recipes"].get("params", [])) > itf["recipe_params"]:
        err.append("recipes.params: víc parametrů než interface.recipe_params")

    nodes = set()
    for mod in cfg["can"]["modules"]:
        t, n = mod.get("type"), mod.get("node")
        if t not in MOD_TYPES:
            err.append(f"can modul {mod.get('role')}: neznámý typ {t}")
            continue
        lo, hi = MOD_TYPES[t]
        if not isinstance(n, int) or not lo <= n <= hi:
            err.append(f"can modul {mod.get('role')}: node {n} mimo rozsah {lo}–{hi} pro typ {t}")
        if n in nodes:
            err.append(f"can: node {n} je dvakrát")
        nodes.add(n)
        for inp in mod.get("inputs", []) or []:
            if inp.get("cmd") and inp["cmd"] not in COMMANDS:
                err.append(f"can modul {mod.get('role')}: neznámý příkaz {inp['cmd']}")
            if "plc_input" in inp and not 0 <= inp["plc_input"] < itf["inputs"]:
                err.append(f"can modul {mod.get('role')}: plc_input mimo rozsah")
    for b in cfg["panel"]["buttons"]:
        if b and b not in COMMANDS:
            err.append(f"panel.buttons: neznámé tlačítko {b}")
    sc = dict(DEFAULT_SCENES)
    sc.update(cfg["lights"].get("state_scene") or {})
    for k in sc:
        if k not in STATE_IDS:
            err.append(f"lights.state_scene: neznámý stav {k}")
    cfg["lights"]["state_scene"] = sc
    looks = {k: dict(v) for k, v in DEFAULT_LOOK.items()}
    for k, v in (cfg["lights"].get("scenes") or {}).items():
        looks[int(k)] = {**looks.get(int(k), {}), **v}
    for n, lk in looks.items():
        if not 0 <= n <= 15:
            err.append(f"lights.scenes: scéna {n} mimo 0–15")
            continue
        try:
            lk["color"] = _color(lk.get("color", 0))
            lk["color2"] = _color(lk.get("color2", 0))
            lk["anim"] = ANIM[lk.get("anim", "on")] if isinstance(lk.get("anim", "on"), str) else int(lk["anim"])
            lk["period"] = max(50, min(60000, int(lk.get("period", 1000))))
            lk["param"] = int(lk.get("param", 50))
        except (KeyError, ValueError) as e:
            err.append(f"lights.scenes {n}: {e}")
    cfg["lights"]["scenes"] = looks
    for m in cfg["can"]["modules"]:
        if m.get("light_role") not in (None, "beacon", "strip"):
            err.append(f"can modul {m.get('role')}: light_role musí být beacon nebo strip")
        if m.get("type") == "light":
            # maják: patra × LED na patro, pásek: segmenty × LED na segment (stejná deska CAN-light)
            if m.get("light_role") == "beacon":
                tiers, ppt = int(m.get("tiers", 9)), int(m.get("pixels_per_tier", 1))
                if not m.get("pixels"):
                    m["pixels"] = tiers * ppt
                # svítí jen horní část majáku (výchozí polovina pater, zaokrouhleno nahoru); 0 = celý
                lit = int(m.get("lit_tiers", (tiers + 1) // 2))
                if not 0 <= lit <= tiers:
                    err.append(f"can modul {m.get('role')}: lit_tiers {lit} mimo 0–{tiers}")
                m["lit_tiers"] = lit
                m["lit_pixels"] = 0 if lit in (0, tiers) else lit * ppt
            elif m.get("light_role") == "strip" and not m.get("pixels"):
                m["pixels"] = int(m.get("segments", 1)) * int(m.get("pixels_per_segment", 1))
            if m.get("pixels") and not 1 <= int(m["pixels"]) <= 150:
                err.append(f"can modul {m.get('role')}: počet pixelů {m['pixels']} mimo 1–150")
        if m.get("type") == "touch":
            ok = {"tap", "hold", "touch", "rotate_cw", "rotate_ccw"}
            n = int(m.get("sectors", 4))
            ok |= {f"sector_{i}" for i in range(1, n + 1)}
            for gname, act in (m.get("gestures") or {}).items():
                if gname not in ok:
                    err.append(f"can modul {m.get('role')}: neznámé gesto {gname} (povolená: {', '.join(sorted(ok))})")
                    continue
                if not isinstance(act, dict):
                    err.append(f"can modul {m.get('role')}: gesto {gname} musí mít cmd, plc_input nebo hmi")
                    continue
                if act.get("cmd") and act["cmd"] not in COMMANDS:
                    err.append(f"can modul {m.get('role')}: gesto {gname}: neznámý příkaz {act['cmd']}")
                if "plc_input" in act and not 0 <= int(act["plc_input"]) < cfg["interface"]["inputs"]:
                    err.append(f"can modul {m.get('role')}: gesto {gname}: plc_input mimo rozsah")
                h = act.get("hmi")
                if h is not None and not re.fullmatch(r"f[1-4]|wheel|nav:\w+", str(h)):
                    err.append(f"can modul {m.get('role')}: gesto {gname}: hmi musí být f1–f4, wheel nebo nav:<obrazovka>")
        if m.get("type") in ("light", "touch"):
            led = str(m.get("led", "state"))
            if not (led == "state" or led.isdigit() or re.fullmatch(r"plc:\d+", led)):
                err.append(f"can modul {m.get('role')}: led musí být state, plc:<index> nebo číslo scény")
        for lp in m.get("lamps", []) or []:
            src = str(lp.get("source", "off"))
            if src not in ("start", "stop", "ack", "on", "off", "breathe") and not re.fullmatch(r"plc:\d+", src):
                err.append(f"can modul {m.get('role')}: neznámý zdroj kontrolky {src}")
    if cfg["plc"]["driver"] not in ("s7", "sim"):
        err.append("plc.driver musí být s7 nebo sim")
    if err:
        raise ConfigError("Chyby v konfiguraci stroje:\n  - " + "\n  - ".join(err))


def hmi_view(cfg: dict) -> dict:
    """Část konfigurace, kterou dostane grafika (bez interních klíčů)."""
    return {
        "machine": cfg.get("machine", {}),
        "steps": cfg["steps"],
        "actuators": cfg["actuators"],
        "alarms": cfg["alarms"],
        "warnings": cfg["warnings"],
        "recipes": cfg["recipes"],
        "states": STATES,
        "panel": {"buttons": cfg["panel"]["buttons"]},
        "hmi": {"require_login": cfg["hmi"]["require_login"]},
        "can": [{k: m.get(k) for k in ("role", "type", "node", "name", "gestures", "led", "sectors")}
                for m in cfg["can"]["modules"]],
        "scenes": cfg["lights"]["scenes"],
        "no_comm_scene": cfg["lights"]["no_comm_scene"],
    }
