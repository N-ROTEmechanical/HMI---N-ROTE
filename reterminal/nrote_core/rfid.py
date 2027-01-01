"""USB RFID čtečka (HID klávesnice) a uživatelé.

Běžné USB čtečky 125 kHz / 13,56 MHz se hlásí jako klávesnice a po přiložení karty „napíšou“
číslo karty a Enter. nrote-core čte přímo zařízení /dev/input/event* a zabere ho exkluzivně
(EVIOCGRAB), takže číslo karty se nikdy nedostane do prohlížeče ani do jiného okna.
Bez závislostí (struct + ioctl), funguje i ve venv.

Uživatelé (jméno, role, úroveň, karta) jsou v data_dir/users.json; grafika je upravuje na obrazovce
Uživatelé a práva a nrote-core je ukládá.
"""
from __future__ import annotations

import asyncio
import fcntl
import glob
import json
import logging
import os
import re
import shutil
import struct
import time

log = logging.getLogger("nrote.rfid")

EV_KEY = 1
EVIOCGRAB = 0x40044590
EVENT = struct.Struct("llHHi")      # struct input_event (timeval, type, code, value)
KEYS = {2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9", 11: "0",
        30: "A", 48: "B", 46: "C", 32: "D", 18: "E", 33: "F",
        79: "1", 80: "2", 81: "3", 75: "4", 76: "5", 77: "6", 71: "7", 72: "8", 73: "9", 82: "0"}
ENTER = (28, 96)


def card_forms(raw: str) -> set[str]:
    """Podoby čísla karty, aby šlo porovnat „04:A3:7F:21“, „04A37F21“ i desítkové „0077823777“.

    Čtečky se liší: některé píšou UID hexadecimálně, jiné desítkově, některé v opačném pořadí bajtů,
    a 125kHz čtečky často jen spodní 3 bajty (8H10D). Vrací čísla jako text, zkrácené tvary s předponou w:."""
    s = re.sub(r"[^0-9A-Fa-f]", "", str(raw)).upper()
    if not s:
        return set()
    vals = []
    if re.fullmatch(r"[0-9]+", s):
        vals.append(int(s))
    if len(s) % 2 == 0 and len(s) <= 16:
        vals.append(int(s, 16))
    forms = set()
    for v in vals:
        n = max(4, (v.bit_length() + 7) // 8)
        b = v.to_bytes(n, "big")
        forms |= {str(v), str(int.from_bytes(b[::-1], "big"))}
        forms.add(f"w:{v & 0xFFFFFF}")
        if v <= 0xFFFFFF:
            forms.add(f"s:{v}")
    return forms


def same_card(a: str, b: str) -> bool:
    fa, fb = card_forms(a), card_forms(b)
    if {f for f in fa & fb if f[1] != ":"}:
        return True
    # shoda jen ve spodních 3 bajtech platí, když jedno z čísel delší není (čtečka 125 kHz víc nepošle)
    low = lambda a, b: any("w:" + f[2:] in b for f in a if f.startswith("s:"))  # noqa: E731
    return low(fa, fb) or low(fb, fa)


# Ukázkoví uživatelé z náhledu (index.html). Jen pro simulaci – na stroji se nikdy nesmí přihlásit.
DEMO_USERS = [
    {"id": "op", "name": "Jana Horáková", "role": "Obsluha", "lvl": 1, "card": "04:A3:7F:21"},
    {"id": "se", "name": "Tomáš Beneš", "role": "Seřizovač", "lvl": 2, "card": "04:9C:11:E8"},
    {"id": "mt", "name": "Servisní technik", "role": "Údržba", "lvl": 3, "card": "04:55:B0:3D"},
    {"id": "ps", "name": "Petr Svoboda", "role": "Obsluha", "lvl": 1, "card": "04:2E:6A:C9"},
    {"id": "lk", "name": "Lucie Králová", "role": "Obsluha", "lvl": 1, "card": "04:D1:08:5B"},
    {"id": "md", "name": "Martin Dvořák", "role": "Obsluha", "lvl": 1, "card": "04:77:F4:90"},
]
_DEMO = {(u["name"], u["card"]) for u in DEMO_USERS}


class Users:
    def __init__(self, data_dir: str, seed: list | None = None, demo: bool = False):
        self.path = os.path.join(data_dir, "users.json")
        self.users: list[dict] = []
        try:
            os.makedirs(data_dir, exist_ok=True)
            self.users = self._read(self.path)
        except FileNotFoundError:
            self.users = list(seed or [])
        except Exception as e:  # noqa: BLE001
            log.error("users.json nelze načíst (%s), poškozený soubor uložen jako users.json.bad", e)
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass
            try:
                self.users = self._read(self.path + ".bak")
                log.warning("uživatelé obnoveni ze zálohy users.json.bak")
            except Exception:  # noqa: BLE001
                self.users = list(seed or [])
        if demo:
            self.users = self.users or [dict(u) for u in DEMO_USERS]
        else:
            n = len(self.users)
            self.users = [u for u in self.users if (u.get("name"), u.get("card")) not in _DEMO]
            if len(self.users) != n:
                log.warning("vynecháno %d ukázkových uživatelů z náhledu", n - len(self.users))
            if not self.users:
                log.warning("není založen žádný uživatel: python -m nrote_core add-user machine.yaml --name … --card …")

    @staticmethod
    def _read(path):
        with open(path, encoding="utf-8") as f:
            u = json.load(f)
        if not isinstance(u, list) or not all(isinstance(x, dict) for x in u):
            raise ValueError("soubor neobsahuje seznam uživatelů")
        return u

    def save(self, users: list[dict]):
        clean = []
        for u in users:
            if isinstance(u, dict) and u.get("id") and u.get("name"):
                clean.append({k: u.get(k) for k in ("id", "name", "role", "lvl", "card", "off") if k in u})
        self.users = clean
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())            # bez toho může po výpadku napájení zůstat prázdný soubor
        os.replace(tmp, self.path)
        try:
            shutil.copyfile(self.path, self.path + ".bak.tmp")
            os.replace(self.path + ".bak.tmp", self.path + ".bak")
            d = os.open(os.path.dirname(self.path) or ".", os.O_RDONLY)
            os.fsync(d)
            os.close(d)
        except OSError as e:
            log.warning("záloha users.json: %s", e)

    def by_card(self, card: str):
        found = [u for u in self.users if u.get("card") and same_card(u["card"], card)]
        if len(found) > 1:
            log.warning("karta odpovídá více uživatelům (%s), nikdo se nepřihlásí", ", ".join(u["name"] for u in found))
            return None
        return found[0] if found else None


class RfidReader:
    """Čte HID čtečku. device: cesta nebo „auto“ (první USB klávesnice v /dev/input/by-id)."""

    def __init__(self, cfg, on_card):
        self.cfg = cfg.get("rfid") or {}
        self.on_card = on_card
        self._stop = False
        self.device = None

    def find(self):
        dev = self.cfg.get("device", "auto")
        if dev and dev != "auto":
            return dev if os.path.exists(dev) else None
        pat = self.cfg.get("match", "")
        cands = sorted(glob.glob("/dev/input/by-id/usb-*-event-kbd"))
        if pat:
            cands = [c for c in cands if re.search(pat, c, re.I)]
        return cands[0] if cands else None

    async def run(self, tags):
        tags.update({"rfid.connected": False, "rfid.device": ""})
        while not self._stop:
            path = await asyncio.to_thread(self.find)
            if not path:
                await asyncio.sleep(3)
                continue
            try:
                await self._read(path, tags)
            except Exception as e:  # noqa: BLE001
                log.warning("čtečka %s: %s", path, e)
            tags.update({"rfid.connected": False})
            await asyncio.sleep(2)

    async def _read(self, path, tags):
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
            except OSError as e:
                log.warning("čtečku %s nelze zabrat exkluzivně (%s) – znaky mohou jít i do prohlížeče", path, e)
            self.device = path
            tags.update({"rfid.connected": True, "rfid.device": path})
            log.info("RFID čtečka %s", path)
            loop = asyncio.get_running_loop()
            q: asyncio.Queue = asyncio.Queue()
            loop.add_reader(fd, lambda: q.put_nowait(None))
            buf, last = "", 0.0
            pending = b""
            try:
                while not self._stop:
                    await q.get()
                    try:
                        data = os.read(fd, EVENT.size * 64)
                    except BlockingIOError:
                        continue
                    if not data:
                        raise OSError("čtečka odpojena")
                    pending += data
                    while len(pending) >= EVENT.size:
                        _, _, typ, code, val = EVENT.unpack_from(pending)
                        pending = pending[EVENT.size:]
                        if typ != EV_KEY or val != 1:
                            continue
                        now = time.monotonic()
                        if now - last > 1.0:
                            buf = ""          # zbytky po přerušeném čtení
                        last = now
                        if code in ENTER:
                            if len(buf) >= 4:
                                self.on_card(buf)
                            buf = ""
                        elif code in KEYS:
                            buf += KEYS[code]
            finally:
                loop.remove_reader(fd)
        finally:
            os.close(fd)
