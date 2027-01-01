"""Adaptér panelu pod displejem: Waveshare ESP32-S3 přes USB, protokol NRP v1 (nrote_panel.py).

Tlačítka START/STOP/KVITACE/TSTOP vyhodnocuje nrote-core (jdou do PLC i bez grafiky),
F1–F4 a kolečko předává grafice. Pro grafiku zároveň poskytuje dřívější rozhraní mostu
panel_bridge.py (řádky J{...}/H[...] přes SSE), takže stávající index.html funguje beze změny.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import nrote_panel as NP

log = logging.getLogger("nrote.esp")


class EspAdapter:
    def __init__(self, cfg, tags, on_button=None, stream_factory=None):
        self.cfg = cfg["panel"]
        self.stream_factory = stream_factory   # testy: náhrada sériového portu
        self.tags = tags
        self.on_button = on_button      # fn(name, pressed: bool)
        self.panel = None
        self.loop = None
        self.di_cnt: list | None = None     # čítače stisků z desky (kontrola ztracených událostí)
        self.di_early: dict[int, int] = {}  # stisk provedený podle čítače dřív, než přišla událost
        self.listeners: list[asyncio.Queue] = []   # SSE klienti (kompatibilita s panel_bridge)
        self.port = ""
        self._stop = False
        self.tags.update({"panel.connected": False, "panel.port": "", "panel.info": {}})

    # ------------------------------------------------------------------ smyčka
    async def run(self):
        self.loop = asyncio.get_running_loop()
        while not self._stop:
            try:
                await asyncio.to_thread(self._open)
                last_ping, missed = 0.0, 0
                while not self._stop:
                    await asyncio.sleep(0.2)
                    if time.monotonic() - last_ping > 1.0:
                        last_ping = time.monotonic()
                        try:
                            await asyncio.to_thread(self.panel.ping)
                            missed = 0
                        except NP.PanelError:       # jedna ztracená odpověď ještě není odpojení
                            missed += 1
                            if missed >= 3:
                                raise
            except Exception as e:  # noqa: BLE001
                if self.tags.get("panel.connected"):
                    log.warning("panel odpojen: %s", e)
                    self._broadcast("X")
                self.tags.update({"panel.connected": False})
                self._close()
                await asyncio.sleep(2)

    def _open(self):
        port = None if self.cfg.get("port", "auto") == "auto" else self.cfg["port"]
        self.di_cnt, self.di_early = None, {}
        self.panel = NP.Panel(port, stream=self.stream_factory() if self.stream_factory else None)
        self.port = getattr(self.panel.io, "port", "") or ""
        info = self.panel.hello()
        if info.get("proto") != NP.PROTO_VER:
            raise NP.PanelError(f"panel mluví protokolem {info.get('proto')}, očekávám {NP.PROTO_VER}")
        n = int(info.get("hr_count") or 0)
        for s in range(0, n, 56):
            vals = self.panel.read_hr(s, min(56, n - s))
            for k, v in enumerate(vals):
                self.panel.hr[s + k] = v
        self.panel.subscribe(25, on_telem=self._telem, on_di=self._di, on_hr=self._hr)
        self.tags.update({"panel.connected": True, "panel.port": self.port, "panel.info": info})
        log.info("panel připojen %s %s", self.port, info)
        self._threadsafe(self._send_hr_all)

    def _close(self):
        if self.panel:
            self.panel.close()
        self.panel = None

    def stop(self):
        self._stop = True
        self._close()

    # ------------------------------------------------------------------ události z desky (vlákno čtení)
    def _threadsafe(self, fn, *a):
        if self.loop:
            self.loop.call_soon_threadsafe(fn, *a)

    def _telem(self, t):
        self._threadsafe(self._on_telem, dict(t))

    def _di(self, d):
        self._threadsafe(self._on_di, dict(d))

    def _hr(self, start, vals):
        self._threadsafe(self._send_hr_all)

    def _on_telem(self, t):
        self._missed_presses(t.get("di_count"))
        st = int(t.get("status") or 0)
        self.tags.update({"panel.wheel.mode": t.get("mode_actual"), "panel.wheel.value": t.get("value"),
                          "panel.status": st, "panel.di": t.get("di"), "panel.totalStop": bool(st & 1)})
        # dřívější formát mostu pro index.html: c = čítače DI, st = stav, m = režim, v = hodnota
        j = {"c": t.get("di_count") or [], "st": st, "m": t.get("mode_actual"), "v": t.get("value"),
             "a": t.get("angle"), "tq": t.get("torque")}
        self._broadcast("J" + json.dumps(j, separators=(",", ":")))

    def _missed_presses(self, cnt):
        """Událost stisku se může na USB ztratit; čítače v telemetrii ji prozradí."""
        if not isinstance(cnt, (list, tuple)):
            return
        names = self.cfg.get("buttons", [])
        for i, name in enumerate(names[:len(cnt)] if self.di_cnt and len(self.di_cnt) == len(cnt) else []):
            if name and 0 < cnt[i] - self.di_cnt[i] < 5:     # jinak restart desky
                log.warning("panel: stisk %s doplněn podle čítače", name)
                self.di_early[i] = cnt[i]
                if self.on_button:
                    self.on_button(name, True)
                    self.on_button(name, False)
        self.di_cnt = list(cnt)

    def _on_di(self, d):
        cnt = d.get("di_count")
        cnt = cnt if isinstance(cnt, (list, tuple)) else []
        pressed, released = int(d.get("pressed") or 0), int(d.get("released") or 0)
        names = self.cfg.get("buttons", [])
        for i, name in enumerate(names):
            if not name:
                continue
            if pressed >> i & 1 and i < len(cnt):
                if self.di_early.pop(i, None) == cnt[i]:
                    continue                                # už provedeno podle čítače
                if self.di_cnt and i < len(self.di_cnt):
                    self.di_cnt[i] = cnt[i]
            if pressed >> i & 1 and self.on_button:
                self.on_button(name, True)
            if released >> i & 1 and self.on_button:
                self.on_button(name, False)

    def _send_hr_all(self):
        if self.panel and self.panel.hr:
            n = max(self.panel.hr) + 1
            self._broadcast("H" + json.dumps([self.panel.hr.get(i, 0) for i in range(n)]))

    # ------------------------------------------------------------------ příkazy
    async def write_hr(self, reg: int, value: int):
        if not self.panel:
            raise NP.PanelError("panel není připojen")
        await asyncio.to_thread(self.panel.write_hr, int(reg), [int(value)])

    async def command(self, code: int):
        if not self.panel:
            raise NP.PanelError("panel není připojen")
        await asyncio.to_thread(self.panel.command, int(code))

    async def compat_cmd(self, line: str) -> bool:
        """Příkazy z index.html ve formátu panel_bridge (hr, hrj, ack, mode, stream)."""
        p = line.split()
        if not p:
            return False
        if p[0] == "hr" and len(p) == 3:
            await self.write_hr(int(p[1]), int(p[2]))
        elif p[0] == "hrj":
            self._send_hr_all()
        elif p[0] == "ack":
            await self.command(NP.Panel.CMD_ACK)
        elif p[0] == "mode" and len(p) == 2:
            await self.write_hr(0, int(p[1]))
        elif p[0] == "stream":
            pass  # telemetrie běží trvale (SUBSCRIBE 25 ms)
        else:
            return False
        return True

    # ------------------------------------------------------------------ SSE posluchači
    def listen(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.listeners.append(q)
        return q

    def unlisten(self, q):
        if q in self.listeners:
            self.listeners.remove(q)

    def _broadcast(self, line):
        for q in list(self.listeners):
            try:
                q.put_nowait(line)
            except asyncio.QueueFull:
                pass


class NoPanel(EspAdapter):
    """Bez panelu (panel.driver: none) – rozhraní pro grafiku zůstává, deska se jen nikdy nepřipojí."""

    async def run(self):
        self.loop = asyncio.get_running_loop()
        while not self._stop:
            await asyncio.sleep(3600)

    async def compat_cmd(self, line):
        return True
