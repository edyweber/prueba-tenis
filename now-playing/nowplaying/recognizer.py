"""Reconocimiento vía Shazam (shazamio) + datos extra de iTunes."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass

log = logging.getLogger(__name__)


class RateLimited(Exception):
    pass


@dataclass
class Track:
    key: str
    title: str
    artist: str
    album: str | None = None
    year: str | None = None
    label: str | None = None
    genre: str | None = None
    cover_url: str | None = None
    apple_id: str | None = None
    shazam_url: str | None = None
    duration: float | None = None  # segundos, si se conoce
    source: str = "shazam"  # "shazam" | "audd"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Match:
    track: Track
    offset: float  # segundos dentro del tema donde EMPIEZA la muestra enviada
    skew: float = 0.0


def _bigger_art(url: str | None, size: int = 800) -> str | None:
    # Las URLs de mzstatic llevan el tamaño en el nombre: .../400x400cc.jpg
    if not url:
        return url
    import re

    return re.sub(r"/\d+x\d+(\w*)\.(jpg|png|webp)$", rf"/{size}x{size}\1.\2", url)


def parse_shazam(resp: dict) -> Match | None:
    matches = resp.get("matches") or []
    track = resp.get("track")
    if not matches or not track:
        return None
    m = matches[0]
    meta: dict[str, str] = {}
    for section in track.get("sections") or []:
        if section.get("type") == "SONG":
            for item in section.get("metadata") or []:
                if "title" in item and "text" in item:
                    meta[item["title"].lower()] = item["text"]
    apple_id = None
    for action in (track.get("hub") or {}).get("actions") or []:
        if action.get("type") == "applemusicplay" and action.get("id"):
            apple_id = str(action["id"])
            break
    images = track.get("images") or {}
    t = Track(
        key=str(track.get("key")),
        title=track.get("title") or "?",
        artist=track.get("subtitle") or "",
        album=meta.get("album") or meta.get("álbum"),
        year=meta.get("released") or meta.get("publicado") or meta.get("lanzamiento"),
        label=meta.get("label") or meta.get("sello"),
        genre=(track.get("genres") or {}).get("primary"),
        cover_url=_bigger_art(images.get("coverarthq") or images.get("coverart")),
        apple_id=apple_id,
        shazam_url=track.get("url"),
    )
    skew = max(abs(m.get("timeskew") or 0.0), abs(m.get("frequencyskew") or 0.0))
    return Match(track=t, offset=float(m.get("offset") or 0.0), skew=skew)


# Identidad estable ante Shazam. shazamio por defecto se presenta en cada
# consulta como un celular distinto (Android viejo al azar, aunque dice ser
# iPhone), con una instalación nueva cada vez y zona horaria de Moscú: no se
# parece a ninguna app real y es fácil de frenar. Acá: siempre el mismo
# iPhone, la misma instalación y la zona horaria local.
IPHONE_UA = "Shazam/4174 CFNetwork/1568.200.51 Darwin/24.1.0"
APP_VERSION = "18.3.0"
TIMEZONE = "America/Argentina/Buenos_Aires"


def _install_id(path: str | None) -> str:
    import uuid
    from pathlib import Path

    if path:
        p = Path(path).expanduser()
        try:
            value = p.read_text().strip()
            if value:
                return value
        except OSError:
            pass
        value = str(uuid.uuid4()).upper()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(value)
        except OSError as e:
            log.debug("No pude guardar el id de instalación: %s", e)
        return value
    return str(uuid.uuid4()).upper()


def _steady_shazam_class():
    import uuid

    from shazamio import Shazam
    from shazamio.converter import Converter
    from shazamio.misc import Device, ShazamUrl

    class SteadyShazam(Shazam):
        install_id = ""
        timezone = TIMEZONE

        def headers(self) -> dict[str, str]:
            return {
                "X-Shazam-Platform": "IPHONE",
                "X-Shazam-AppVersion": APP_VERSION,
                "Accept": "*/*",
                "Accept-Language": self.language,
                "Accept-Encoding": "gzip, deflate",
                "User-Agent": IPHONE_UA,
            }

        async def send_recognize_request_v2(self, sig, proxy=None):
            data = Converter.data_search(self.timezone, sig.signature.uri, sig.signature.samples, sig.timestamp)
            return await self.http_client.request(
                "POST",
                ShazamUrl.SEARCH_FROM_FILE.format(
                    language=self.language,
                    device=Device.IPHONE.value,
                    endpoint_country=self.endpoint_country,
                    uuid_1=self.install_id,  # la instalación: siempre la misma
                    uuid_2=str(uuid.uuid4()).upper(),  # esta consulta
                ),
                headers=self.headers(),
                proxy=proxy,
                json=data,
            )

    return SteadyShazam


class ShazamRecognizer:
    def __init__(
        self,
        language: str = "es-ES",
        country: str = "AR",
        timeout: float = 8.0,
        fetch_duration: bool = True,
        install_id_file: str | None = None,
    ):
        self.language = language
        self.country = country
        self.install_id = _install_id(install_id_file)
        # Shazam dice cuánto esperar antes de volver a preguntar ("retryms");
        # la app oficial lo respeta. Reloj: time.monotonic.
        self.not_before = 0.0
        self._shazam = self._new_client()
        self.timeout = timeout
        self.fetch_duration = fetch_duration
        self._duration_cache: dict[str, float | None] = {}
        self._session = None

    def _new_client(self):
        from aiohttp_retry import ExponentialRetry
        from shazamio.client import HTTPClient

        # shazamio por defecto reintenta hasta 20 veces con esperas de hasta
        # 60 s: eso hace que un intento "colgado" tarde un minuto. Acá
        # preferimos fallar rápido; el motor ya hace intentos superpuestos.
        http = HTTPClient(retry_options=ExponentialRetry(attempts=2, start_timeout=0.3, max_timeout=1.0, statuses={500, 502, 503, 504}))
        cls = _steady_shazam_class()
        client = cls(language=self.language, endpoint_country=self.country, http_client=http)
        client.install_id = self.install_id
        return client

    async def reset(self) -> None:
        """Conexión nueva con Shazam (como al reiniciar la app). Se usa cuando
        Shazam sigue bloqueando: a veces el bloqueo queda atado a la conexión."""
        old, self._shazam = self._shazam, self._new_client()
        try:
            await old.close()
        except Exception as e:  # noqa: BLE001
            log.debug("Cerrar la conexión vieja falló: %s", e)

    async def recognize(self, wav: bytes) -> Match | None:
        from shazamio import RateLimited as ShzRateLimited

        try:
            resp = await asyncio.wait_for(self._shazam.recognize(wav), self.timeout)
        except ShzRateLimited as e:
            raise RateLimited(str(e)) from e
        retry_ms = resp.get("retryms") if isinstance(resp, dict) else None
        if isinstance(retry_ms, (int, float)) and 0 < retry_ms <= 120_000:
            import time

            self.not_before = time.monotonic() + retry_ms / 1000.0
        return parse_shazam(resp)

    async def duration_for(self, track: Track) -> float | None:
        """Duración del tema vía iTunes (API pública): por id de Apple Music si
        Shazam lo dio, y si no, buscando por artista y título."""
        if not self.fetch_duration:
            return None
        cache_key = track.apple_id or f"{track.artist}|{track.title}".lower()
        if cache_key in self._duration_cache:
            return self._duration_cache[cache_key]
        dur = None
        try:
            import aiohttp

            if self._session is None:
                self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout))
            from .audd import clean_title, pick_itunes

            # El id de Apple Music que da Shazam puede ser de la tienda de
            # Argentina: probar en esa tienda y en la de EE.UU.
            countries = [c for c in (self.country, "US") if c]
            countries = list(dict.fromkeys(countries))
            for country in countries if track.apple_id else []:
                params = {"id": track.apple_id, "country": country}
                async with self._session.get("https://itunes.apple.com/lookup", params=params) as r:
                    # iTunes responde text/javascript: no validar content-type.
                    data = await r.json(content_type=None)
                results = (data.get("results") or []) if isinstance(data, dict) else []
                if results and results[0].get("trackTimeMillis"):
                    dur = results[0]["trackTimeMillis"] / 1000.0
                    break
            for country in countries if dur is None else []:
                # Sin "(2007 Remaster)" y similares: la búsqueda encuentra más.
                params = {"term": f"{track.artist} {clean_title(track.title)}", "entity": "song", "limit": "25", "country": country}
                async with self._session.get("https://itunes.apple.com/search", params=params) as r:
                    data = await r.json(content_type=None)
                best = pick_itunes((data or {}).get("results") or [], track)
                if best and best.get("trackTimeMillis"):
                    dur = best["trackTimeMillis"] / 1000.0
                    break
        except Exception as e:  # noqa: BLE001 - es un dato opcional
            log.info("No pude buscar la duración en iTunes: %s", e)
        if dur:
            log.info("Duración de %s: %d:%02d", track.title, int(dur) // 60, int(dur) % 60)
        else:
            log.info("Sin duración para %s — %s", track.artist, track.title)
        self._duration_cache[cache_key] = dur
        return dur

    async def close(self) -> None:
        await self._shazam.close()
        if self._session is not None:
            await self._session.close()
