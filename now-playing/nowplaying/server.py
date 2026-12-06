"""Servidor web local: sirve la pantalla y empuja cambios por Server-Sent Events."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import web

from .engine import Engine
from .history import History

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class Hub:
    """Reparte eventos a todos los navegadores conectados."""

    def __init__(self) -> None:
        self.queues: set[asyncio.Queue] = set()

    def publish(self, kind: str, data: dict) -> None:
        msg = f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for q in list(self.queues):
            if q.qsize() < 100:
                q.put_nowait(msg)


def _with_wallclock(data: dict) -> dict:
    # La posición se manda junto con la hora real del momento, para que el
    # navegador la interpole sin depender de recibir eventos.
    data = dict(data)
    data["sent_at"] = time.time()
    return data


def build_app(engine: Engine, hub: Hub, history: History) -> web.Application:
    app = web.Application()

    async def index(_req):
        return web.FileResponse(STATIC / "index.html")

    async def state(_req):
        return web.json_response(_with_wallclock(engine.snapshot()) | {"history": history.recent(12), "stats": engine.stats})

    async def hist(req):
        n = int(req.query.get("n", 50))
        return web.json_response(history.recent(min(n, 500)))

    async def events(req):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await resp.prepare(req)
        q: asyncio.Queue = asyncio.Queue()
        hub.queues.add(q)
        try:
            first = _with_wallclock(engine.snapshot()) | {"history": history.recent(12)}
            await resp.write(f"event: state\ndata: {json.dumps(first, ensure_ascii=False)}\n\n".encode())
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    msg = ": ping\n\n"
                await resp.write(msg.encode())
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            hub.queues.discard(q)
        return resp

    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/history", hist)
    app.router.add_get("/events", events)
    app.router.add_static("/static/", STATIC)
    return app


def make_event_handler(hub: Hub, history: History):
    def on_event(kind: str, data: dict) -> None:
        if kind == "track" and data.get("new") and data.get("track"):
            history.add(data["track"])
            data = data | {"history": history.recent(12)}
        hub.publish(kind, _with_wallclock(data))

    return on_event


async def level_pump(engine: Engine, hub: Hub, period: float = 0.25) -> None:
    """Nivel de entrada para el vúmetro de la pantalla."""
    while True:
        hub.publish("level", {"level_db": round(engine.level_db, 1), "status": engine.status, "searching": engine.session is not None})
        await asyncio.sleep(period)
