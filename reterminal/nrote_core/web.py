"""HTTP server pro grafiku (kiosk) a servis.

  GET  /                 HMI (index.html z repozitáře) s připojeným klientem /nrote-live.js
  GET  /ws               WebSocket: tagy, události, příkazy (viz docs/reterminal.md)
  GET  /service          servisní stránka: stav PLC, CAN modulů, panelu, simulace
  GET  /api/state        všechny tagy (JSON)
  GET  /api/config       konfigurace stroje pro grafiku
  GET  /api/ping, /api/events, POST /api/cmd   rozhraní dřívějšího mostu panel_bridge.py
"""
from __future__ import annotations

import asyncio
import json
import math
import logging
import os

from aiohttp import WSMsgType, web

from .config import hmi_view

log = logging.getLogger("nrote.web")
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")


def _json(o):
    try:
        return json.dumps(o, ensure_ascii=False, default=str, allow_nan=False)
    except ValueError:                      # NaN/Infinity nejsou platný JSON, prohlížeč by zprávu zahodil
        return json.dumps(_finite(o), ensure_ascii=False, default=str)


def _finite(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    return o


class Web:
    def __init__(self, core):
        self.core = core
        self.app = web.Application()
        r = self.app.router
        r.add_get("/", self.index)
        r.add_get("/index.html", self.index)
        r.add_get("/nrote-live.js", self.static_file("nrote-live.js", "application/javascript"))
        r.add_get("/service", self.static_file("service.html", "text/html"))
        r.add_get("/sim", self.static_file("sim.html", "text/html"))
        r.add_get("/ws", self.ws)
        r.add_get("/api/state", self.state)
        r.add_get("/api/config", self.config)
        r.add_get("/api/ping", self.ping)
        r.add_get("/api/events", self.sse)
        r.add_post("/api/cmd", self.compat_cmd)

    # ------------------------------------------------------------------ stránky
    async def index(self, req):
        path = self.core.hmi_path
        if not os.path.exists(path):
            return web.Response(status=404, text=f"HMI nenalezeno: {path}")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        tag = '<script src="/nrote-live.js"></script>'
        i = html.rfind("</body>")
        html = html[:i] + tag + html[i:] if i >= 0 else html + tag
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    def static_file(self, name, ctype):
        async def h(req):
            with open(os.path.join(STATIC, name), encoding="utf-8") as f:
                return web.Response(text=f.read(), content_type=ctype, headers={"Cache-Control": "no-store"})
        return h

    async def state(self, req):
        return web.Response(text=_json(self.core.tags.values), content_type="application/json")

    async def config(self, req):
        return web.Response(text=_json(hmi_view(self.core.cfg)), content_type="application/json")

    # ------------------------------------------------------------------ WebSocket
    async def ws(self, req):
        origin = req.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != req.host:      # cizí stránka v prohlížeči
            return web.Response(status=403, text="nepovolený původ")
        ws = web.WebSocketResponse(heartbeat=10)
        await ws.prepare(req)
        q = self.core.tags.queue()
        evq: asyncio.Queue = asyncio.Queue(maxsize=100)
        push_ev = lambda ev: evq.full() or evq.put_nowait(ev)  # noqa: E731
        self.core.logic.listeners.append(push_ev)
        await ws.send_str(_json({"t": "hello", "config": hmi_view(self.core.cfg), "tags": self.core.tags.values,
                                 "sim": self.core.sim is not None, "users": self.core.users.users}))

        async def sender():
            while True:
                diff = await q.get()
                await asyncio.sleep(0.03)        # dávkování změn
                while not q.empty():
                    diff.update(q.get_nowait())
                await ws.send_str(_json({"t": "tags", "tags": diff}))

        async def ev_sender():
            while True:
                await ws.send_str(_json({"t": "event", "event": await evq.get()}))

        tasks = [asyncio.create_task(sender()), asyncio.create_task(ev_sender())]
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    await self.handle(json.loads(msg.data), ws)
                except Exception as e:  # noqa: BLE001
                    log.warning("ws zpráva %s: %s", msg.data[:200], e)
                    await ws.send_str(_json({"t": "error", "error": str(e)}))
        finally:
            for t in tasks:
                t.cancel()
            self.core.tags.unqueue(q)
            if push_ev in self.core.logic.listeners:
                self.core.logic.listeners.remove(push_ev)
        return ws

    def _need(self, level, what):
        if not self.core.logic.allowed(level):
            raise ValueError(f"{what}: chybí oprávnění, přihlaste se kartou s vyšší úrovní")

    async def handle(self, m, ws):
        c, lg, plc = self.core, self.core.logic, self.core.plc
        t = m.get("t")
        if t == "cmd":
            lg.command(m["cmd"], "hmi", int(m.get("arg", 0)))
        elif t == "user":
            # přihlásit se jde jen kartou (rfid_card); odsud jen odhlásit. V simulaci i přihlásit.
            if not m.get("user") or c.sim:
                lg.set_user(m.get("user"))
        elif t == "speed":
            plc.set_speed(int(m["value"]))
        elif t == "manual":
            self._need(2, "ruční ovládání")
            plc.manual_cmd(int(m["index"]), int(m["cmd"]), float(m.get("speed", 0)), float(m.get("target", 0)))
        elif t == "users":
            self._need(3, "správa uživatelů")
            c.users.save(list(m.get("users", [])))
        elif t == "rfid_assign":
            lg.assign_mode = bool(m.get("on"))
        elif t == "can":
            if m.get("action") in ("commission", "configure", "readdress"):
                self._need(3, "nastavení CAN modulů")
                if c.tags.get("plc.alive") and c.tags.get("plc.StateName") in ("run", "stopping", "homing", "material"):
                    raise ValueError("CAN moduly nelze nastavovat za chodu stroje")
            def reply(o):
                asyncio.ensure_future(ws.send_str(_json(o)))
            async def job():
                try:
                    await c.can_action(m, reply)
                except Exception as e:  # noqa: BLE001
                    reply({"t": "can", "error": str(e)})
            asyncio.ensure_future(job())
        elif t == "recipe":
            self._need(1, "výběr receptury")
            plc.recipe(int(m["number"]), list(m.get("params", [])))
        elif t == "panel_hr":
            await c.esp.write_hr(int(m["reg"]), int(m["value"]))
        elif t == "sim" and c.sim:
            try:
                await c.sim_action(m)
            except (ValueError, KeyError, StopIteration) as e:
                await ws.send_str(_json({"t": "event", "event": {"kind": "warn", "text": f"simulace: {e}", "source": "sim", "t": 0}}))
        elif t == "ping":
            await ws.send_str(_json({"t": "pong"}))
        else:
            raise ValueError(f"neznámá zpráva {t}")

    # ------------------------------------------------------------------ kompatibilita s panel_bridge.py
    async def ping(self, req):
        e = self.core.esp
        return web.json_response({"bridge": True, "core": True, "port": e.port,
                                  "connected": bool(self.core.tags.get("panel.connected"))})

    async def sse(self, req):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
        await resp.prepare(req)
        q = self.core.esp.listen()
        self.core.esp._send_hr_all()
        try:
            while True:
                try:
                    line = await asyncio.wait_for(q.get(), 5)
                    await resp.write(f"data: {line}\n\n".encode())
                except asyncio.TimeoutError:
                    await resp.write(b": ping\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.core.esp.unlisten(q)
        return resp

    async def compat_cmd(self, req):
        line = (await req.text()).strip()
        try:
            ok = await self.core.esp.compat_cmd(line)
        except Exception as e:  # noqa: BLE001
            return web.Response(status=503, text=str(e))
        return web.Response(status=200 if ok else 400, text="ok" if ok else "nepovolený příkaz")

    async def start(self, host, port):
        runner = web.AppRunner(self.app, access_log=None, shutdown_timeout=1)   # otevřený displej nesmí zdržet restart
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        log.info("HMI na http://%s:%s/  servis http://%s:%s/service", host, port, host, port)
        return runner
