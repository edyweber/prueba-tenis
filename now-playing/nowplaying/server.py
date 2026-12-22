"""Servidor web local: sirve la pantalla y empuja cambios por Server-Sent Events."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import web

from .config import DisplayConfig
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


IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def idle_images(display: DisplayConfig) -> list[Path]:
    """Imágenes de reposo: un archivo, o las de una carpeta (orden alfabético)."""
    if not display.idle_image:
        return []
    p = Path(display.idle_image).expanduser()
    if p.is_file():
        return [p]
    if p.is_dir():
        return sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXT)
    log.warning("idle_image no existe: %s", p)
    return []


def _captions(imgs: list[Path]) -> dict[str, str]:
    """Epígrafes (título · autor, año) de captions.json, si la carpeta lo tiene."""
    if not imgs:
        return {}
    f = imgs[0].parent / "captions.json"
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return {}
    from .paintings import caption_text

    return {k: caption_text(v) for k, v in data.items() if isinstance(v, dict)}


@web.middleware
async def no_stale_cache(request, handler):
    """La pantalla siempre pregunta si hay una versión nueva de la página, el
    CSS y el JS (si no cambió, el servidor responde "304" y no se baja de
    nuevo). Así una recarga común o un reinicio muestran los cambios."""
    resp = await handler(request)
    if request.path == "/" or request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def build_app(engine: Engine, hub: Hub, history: History, display: DisplayConfig | None = None) -> web.Application:
    app = web.Application(middlewares=[no_stale_cache])
    display = display or DisplayConfig()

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

    async def display_info(_req):
        # Se vuelve a leer la carpeta en cada pedido: se pueden agregar fotos
        # sin reiniciar. La pantalla pide solo por índice (no por ruta).
        imgs = idle_images(display)
        stamp = int(max((f.stat().st_mtime for f in imgs), default=0))
        captions = _captions(imgs)
        fit = display.photo_fit
        if fit not in ("cover", "contain"):
            fit = "contain" if captions else "cover"
        return web.json_response({
            "images": [f"/idle-image/{i}?v={stamp}" for i in range(len(imgs))],
            "captions": [captions.get(f.name, "") for f in imgs] if captions and display.show_caption else [],
            "fit": fit,
            "slide_seconds": display.slide_seconds,
            "show_recent": display.show_recent,
        })

    async def idle_image(req):
        imgs = idle_images(display)
        try:
            return web.FileResponse(imgs[int(req.match_info["n"])])
        except (ValueError, IndexError):
            raise web.HTTPNotFound()

    app.router.add_get("/", index)
    app.router.add_get("/api/display", display_info)
    app.router.add_get("/idle-image/{n}", idle_image)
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
        hub.publish("level", {
            "level_db": round(engine.level_db, 1),
            "status": engine.status,
            "searching": engine.session is not None,
            "shazam": engine.shazam_info(),
        })
        await asyncio.sleep(period)
