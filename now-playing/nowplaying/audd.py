"""Respaldo vía AudD (https://audd.io): solo se usa cuando Shazam bloquea.

AudD es pago (las primeras 300 consultas son gratis), así que se cuida cada
consulta: tope diario y conteo guardado en disco (sobrevive reinicios)."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from pathlib import Path

from .recognizer import Match, Track, _bigger_art

log = logging.getLogger(__name__)

API_URL = "https://api.audd.io/"


class AudDUnavailable(Exception):
    """Clave inválida, sin saldo o tope diario: no volver a intentar por un rato."""


def _timecode(tc: str | None) -> float:
    try:
        parts = [float(p) for p in str(tc).split(":")]
    except ValueError:
        return 0.0
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return secs


def parse_audd(resp: dict) -> Match | None:
    if resp.get("status") == "error":
        err = resp.get("error") or {}
        raise AudDUnavailable(f"AudD: {err.get('error_message') or err} (código {err.get('error_code')})")
    r = resp.get("result")
    if not r:
        return None
    am = r.get("apple_music") or {}
    sp = r.get("spotify") or {}
    apple_id = str((am.get("playParams") or {}).get("id") or "") or None
    cover = None
    art = (am.get("artwork") or {}).get("url")
    if art:
        cover = _bigger_art(art.replace("{w}", "800").replace("{h}", "800"))
    elif (sp.get("album") or {}).get("images"):
        cover = sp["album"]["images"][0].get("url")
    dur_ms = am.get("durationInMillis") or sp.get("duration_ms")
    year = (r.get("release_date") or "")[:4] or None
    title = r.get("title") or "?"
    artist = r.get("artist") or ""
    t = Track(
        key="audd:" + (apple_id or f"{artist}|{title}".lower()),
        title=title,
        artist=artist,
        album=r.get("album"),
        year=year,
        label=r.get("label"),
        genre=(am.get("genreNames") or [None])[0],
        cover_url=cover,
        apple_id=apple_id,
        shazam_url=r.get("song_link"),
        duration=dur_ms / 1000.0 if dur_ms else None,
        source="audd",
    )
    return Match(track=t, offset=_timecode(r.get("timecode")))


class AudDRecognizer:
    def __init__(self, token: str, daily_limit: int = 25, timeout: float = 15.0, usage_file: str | None = None):
        self.token = token
        self.daily_limit = daily_limit
        self.timeout = timeout
        self.usage_path = Path(usage_file).expanduser() if usage_file else None
        self.usage = {"date": "", "today": 0, "total": 0}
        if self.usage_path and self.usage_path.exists():
            try:
                self.usage.update(json.loads(self.usage_path.read_text()))
            except (OSError, ValueError):
                pass
        self._session = None

    def _today(self) -> str:
        return dt.date.today().isoformat()

    def available(self) -> bool:
        if self.usage.get("date") != self._today():
            return True
        return self.usage.get("today", 0) < self.daily_limit

    def _count(self) -> None:
        if self.usage.get("date") != self._today():
            self.usage["date"] = self._today()
            self.usage["today"] = 0
        self.usage["today"] += 1
        self.usage["total"] = self.usage.get("total", 0) + 1
        if self.usage_path:
            try:
                self.usage_path.parent.mkdir(parents=True, exist_ok=True)
                self.usage_path.write_text(json.dumps(self.usage))
            except OSError as e:
                log.debug("No pude guardar el uso de AudD: %s", e)

    async def recognize(self, wav: bytes) -> Match | None:
        import aiohttp

        if not self.available():
            raise AudDUnavailable(f"AudD: tope diario alcanzado ({self.daily_limit})")
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout))
        form = aiohttp.FormData()
        form.add_field("api_token", self.token)
        form.add_field("return", "apple_music,spotify")
        form.add_field("file", wav, filename="muestra.wav", content_type="audio/wav")
        self._count()
        log.info("Consulta a AudD (hoy %d de %d; total %d)", self.usage["today"], self.daily_limit, self.usage["total"])
        async with self._session.post(API_URL, data=form) as r:
            data = await r.json(content_type=None)
        match = parse_audd(data if isinstance(data, dict) else {})
        if match is not None and (not match.track.cover_url or not match.track.duration):
            await self._itunes_fill(match.track)
        return match

    async def _itunes_fill(self, track: Track) -> None:
        """AudD a veces no trae tapa: buscarla en iTunes (gratis) por artista y tema."""
        try:
            params = {"term": f"{track.artist} {clean_title(track.title)}", "entity": "song", "limit": "10"}
            async with self._session.get("https://itunes.apple.com/search", params=params) as r:
                data = await r.json(content_type=None)
            results = (data or {}).get("results") or []
        except Exception as e:  # noqa: BLE001 - dato opcional
            log.debug("Búsqueda en iTunes falló: %s", e)
            return
        best = pick_itunes(results, track)
        if best is None:
            log.info("iTunes no tiene la tapa de %s — %s", track.artist, track.title)
            return
        if not track.cover_url and best.get("artworkUrl100"):
            track.cover_url = _bigger_art(best["artworkUrl100"])
        if not track.duration and best.get("trackTimeMillis"):
            track.duration = best["trackTimeMillis"] / 1000.0
        if not track.album:
            track.album = best.get("collectionName")
        if not track.apple_id and best.get("trackId"):
            track.apple_id = str(best["trackId"])

    async def duration_for(self, track: Track) -> float | None:
        return track.duration

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


def _norm(s: str | None) -> str:
    import unicodedata

    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\(.*?\)|\[.*?\]| - .*$", "", s)  # (Remastered), - Live, etc.
    return re.sub(r"[^a-z0-9]+", "", s)


def clean_title(s: str | None) -> str:
    """Título sin agregados entre paréntesis ni "- Remastered ..." (para buscar)."""
    s = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", s or "")
    s = re.sub(r"\s+-\s+.*$", "", s)
    return s.strip(" .") or (s or "")


def pick_itunes(results: list, track: Track) -> dict | None:
    """El resultado de iTunes que corresponde al tema (mismo título y artista)."""
    for r in results:
        cand = Track(key="", title=r.get("trackName") or "", artist=r.get("artistName") or "")
        if same_song(cand, Track(key="x", title=track.title, artist=track.artist)):
            return r
    return None


def same_song(a: Track, b: Track) -> bool:
    """Mismo tema aunque venga de servicios distintos (claves distintas)."""
    if a.key == b.key:
        return True
    if a.apple_id and b.apple_id and a.apple_id == b.apple_id:
        return True
    ta, tb = _norm(a.title), _norm(b.title)
    if not ta or ta != tb:
        return False
    aa, ab = _norm(a.artist), _norm(b.artist)
    return bool(aa and ab and (aa in ab or ab in aa))
