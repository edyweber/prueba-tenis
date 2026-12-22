"""Punto de entrada.

    python -m nowplaying run [--config config.toml] [--file prueba.wav] [--demo]
    python -m nowplaying devices      # lista micrófonos
    python -m nowplaying levels       # muestra el nivel del mic para calibrar silence_db
    python -m nowplaying music        # prueba el detector local de música con el mic
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path

from aiohttp import web

from .audio import FileCapture, MicCapture, RingBuffer
from .config import load_config
from .engine import Engine
from .history import History
from .recognizer import Match, ShazamRecognizer, Track
from .server import Hub, build_app, level_pump, make_event_handler

log = logging.getLogger("nowplaying")


class DemoRecognizer:
    """Reconocedor falso para probar la pantalla sin internet."""

    TRACKS = [
        Track(key="demo1", title="Tema de prueba", artist="Artista Demo", album="Disco Demo", year="1977", duration=215.0, cover_url="/static/demo-cover.svg"),
        Track(key="demo2", title="Otro tema", artist="Banda Demo", album="Lado B", year="1983", duration=180.0),
    ]

    def __init__(self) -> None:
        self.i = 0
        self.t0 = time.monotonic()

    async def recognize(self, wav: bytes) -> Match | None:
        await asyncio.sleep(0.8)
        idx = int((time.monotonic() - self.t0) // 60) % len(self.TRACKS)
        return Match(track=Track(**self.TRACKS[idx].to_dict()), offset=(time.monotonic() - self.t0) % 60)

    async def duration_for(self, track: Track) -> float | None:
        return track.duration

    async def close(self) -> None:
        pass


async def run(args) -> None:
    cfg = load_config(args.config)
    buf = RingBuffer(cfg.audio.samplerate, cfg.audio.buffer_seconds)
    if args.file:
        capture = FileCapture(buf, args.file, loop=args.loop, block_seconds=cfg.audio.block_seconds)
    else:
        device = cfg.audio.device
        if isinstance(device, str) and device.isdigit():
            device = int(device)
        capture = MicCapture(buf, device=device, channels=cfg.audio.channels, block_seconds=cfg.audio.block_seconds)

    fallback = None
    if args.demo:
        recognizer = DemoRecognizer()
    else:
        rc = cfg.recognizer
        data_dir = Path(cfg.server.history_db).expanduser().parent
        recognizer = ShazamRecognizer(
            rc.language, rc.country, rc.timeout_seconds, rc.fetch_duration,
            install_id_file=str(data_dir / "shazam_install_id"),
        )
        if rc.audd_token:
            from .audd import AudDRecognizer

            usage = str(data_dir / "audd_usage.json")
            fallback = AudDRecognizer(rc.audd_token, rc.audd_daily_limit, usage_file=usage)
            log.info("Respaldo AudD activado (hasta %d consultas por día)", rc.audd_daily_limit)

    detector = None
    if cfg.engine.music_detect and not args.demo:  # el demo usa tonos, no música
        from .musicdetect import MusicDetector

        detector = MusicDetector()

    hub = Hub()
    history = History(cfg.server.history_db)
    engine = Engine(
        cfg.engine, buf, recognizer, fallback=fallback, detector=detector,
        on_event=make_event_handler(hub, history),
    )

    app = build_app(engine, hub, history, cfg.display)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, cfg.server.host, cfg.server.port)
    await site.start()
    log.info("Pantalla en http://%s:%d", "localhost" if cfg.server.host == "0.0.0.0" else cfg.server.host, cfg.server.port)

    capture.start()
    try:
        await asyncio.gather(engine.run(), level_pump(engine, hub))
    finally:
        capture.stop()
        await recognizer.close()
        if fallback is not None:
            await fallback.close()
        await runner.cleanup()


def devices() -> None:
    import sounddevice as sd

    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            print(f"{i:3d}  {d['name']}  ({d['max_input_channels']} ch, {int(d['default_samplerate'])} Hz)")


def levels(args) -> None:
    cfg = load_config(args.config)
    buf = RingBuffer(cfg.audio.samplerate, 5)
    cap = MicCapture(buf, device=cfg.audio.device, channels=cfg.audio.channels)
    cap.start()
    print(f"silence_db actual: {cfg.engine.silence_db} dBFS. Ctrl+C para salir.")
    print("Medí con el equipo en pausa y sonando; poné silence_db entre ambos valores.")
    try:
        while True:
            time.sleep(0.25)
            db = buf.level_db(0.5)
            bar = "#" * max(0, int((db + 80) / 1.5))
            mark = "SONIDO " if db > cfg.engine.silence_db else "silencio"
            print(f"\r{db:7.1f} dBFS {mark} |{bar:<54}|", end="", flush=True)
    except KeyboardInterrupt:
        print()
    finally:
        cap.stop()


def music(args) -> None:
    """Prueba del detector local: cada 2 s dice si oye música y qué oye.
    (Sin acentos en la salida: por VNC no se pueden copiar.)"""
    from .musicdetect import MusicDetector

    cfg = load_config(args.config)
    det = MusicDetector()
    if not det.available:
        print("Detector NO disponible: correr .venv/bin/pip install -r requirements.txt")
        return
    thr = cfg.engine.music_threshold
    if args.file:
        import wave

        import numpy as np

        with wave.open(args.file) as w:
            sr, ch = w.getframerate(), w.getnchannels()
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        x = x.reshape(-1, ch).mean(axis=1)
        step = int(4 * sr)
        for i in range(0, max(1, len(x) - step + 1), step):
            score, top = det._analyze(x[i:i + step], sr)
            print(f"{i / sr:6.0f}s  musica={score:.2f} {'SI' if score >= thr else 'no'}  ({top})")
        return
    buf = RingBuffer(cfg.audio.samplerate, 6)
    cap = MicCapture(buf, device=cfg.audio.device, channels=cfg.audio.channels)
    cap.start()
    print(f"Umbral music_threshold = {thr}. Ctrl+C para salir.")
    try:
        time.sleep(4)
        while True:
            t0 = time.monotonic()
            score, top = det._analyze(buf.latest(cfg.engine.music_window), buf.samplerate)
            ms = (time.monotonic() - t0) * 1000
            print(f"{buf.level_db(2.0):6.1f} dBFS  musica={score:.2f} {'SI' if score >= thr else 'no'}  "
                  f"({top})  [{ms:.0f} ms]", flush=True)
            time.sleep(2)
    except KeyboardInterrupt:
        print()
    finally:
        cap.stop()


def pinturas(args) -> None:
    from .paintings import download

    download(args.carpeta, args.cantidad)
    print()
    print("Para usarlas, en config.toml (seccion [display]):")
    print(f'  idle_image = "{Path(args.carpeta).expanduser()}"')
    print("  slide_seconds = 300")
    print("y despues: systemctl --user restart now-playing")


def main() -> None:
    p = argparse.ArgumentParser(prog="nowplaying")
    p.add_argument("-c", "--config", help="archivo TOML de configuración")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="arranca la app (por defecto)")
    r.add_argument("--file", help="usar un WAV en vez del micrófono (pruebas)")
    r.add_argument("--loop", action="store_true", help="repetir el WAV")
    r.add_argument("--demo", action="store_true", help="reconocedor falso, sin internet")
    sub.add_parser("devices", help="listar micrófonos")
    sub.add_parser("levels", help="medidor de nivel para calibrar")
    m = sub.add_parser("music", help="probar el detector local de música")
    m.add_argument("--file", help="analizar un WAV en vez del micrófono")
    pt = sub.add_parser("pinturas", help="bajar pinturas famosas para el fondo en reposo")
    pt.add_argument("--carpeta", default="~/Pictures/pinturas")
    pt.add_argument("--cantidad", type=int, default=80)
    args = p.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    if args.cmd == "devices":
        devices()
    elif args.cmd == "levels":
        levels(args)
    elif args.cmd == "music":
        music(args)
    elif args.cmd == "pinturas":
        pinturas(args)
    else:
        for attr, default in (("file", None), ("loop", False), ("demo", False)):
            if not hasattr(args, attr):
                setattr(args, attr, default)
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
