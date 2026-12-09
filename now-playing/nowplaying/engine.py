"""Motor de reconocimiento.

Por qué es más rápido que el enfoque clásico ("grabar 10 s → preguntar a
Shazam → dormir → repetir"):

1. Captura continua en buffer circular: el audio ya está grabado cuando
   decidimos preguntar. No hay tiempo muerto de grabación.
2. Intentos escalonados y superpuestos: a los 3 s de detectar música se manda
   un primer intento con 3 s de audio; a los 5 s otro con 5 s, a los 8 s otro
   con 8 s… sin esperar a que termine el anterior. El primero que acierta gana.
   Shazam suele reconocer con 3–5 s, así que normalmente el tema aparece en
   ~4–6 s en lugar de 12–20 s.
3. Detección de cambio de tema sin preguntar todo el tiempo:
   - silencio entre temas (vinilo, CD con pausas) → reconocer apenas vuelve
     el sonido;
   - fin previsto del tema (offset que devuelve Shazam + duración de iTunes)
     → empezar a reconocer justo cuando debería arrancar el siguiente;
   - cambio brusco del espectro (discos gapless, mixes);
   - verificación periódica como red de seguridad.
4. Sin reintentos HTTP larguísimos (ver recognizer.py) y con backoff
   razonable si Shazam limita pedidos.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Protocol

import numpy as np

from .audio import RingBuffer, to_wav_bytes
from .config import EngineConfig
from .audd import AudDUnavailable, same_song
from .recognizer import Match, RateLimited, Track

log = logging.getLogger(__name__)


class Recognizer(Protocol):
    async def recognize(self, wav: bytes) -> Match | None: ...
    async def duration_for(self, track: Track) -> float | None: ...


@dataclass
class Attempt:
    id: int
    kind: str  # "session" | "verify"
    session: int
    window: float
    sample_start: float  # tiempo de reloj del inicio de la muestra
    started: float
    task: asyncio.Task | None = None
    fallback: bool = False  # consulta al respaldo (AudD) en vez de Shazam


@dataclass
class Session:
    id: int
    start: float
    reason: str
    due: list[float] = field(default_factory=list)  # tiempos absolutos
    attempts: int = 0
    misses: int = 0  # respuestas reales "no lo conozco" en esta búsqueda
    fallback_used: int = 0  # consultas al respaldo en esta búsqueda


class ChangeDetector:
    """Detecta cambios bruscos de "timbre" (perfil espectral) comparando el
    último par de segundos contra el promedio desde que se identificó el tema.
    Independiente del volumen (se normaliza cada perfil)."""

    BANDS = 24

    def __init__(self, samplerate: int):
        self.samplerate = samplerate
        lo, hi = 80.0, min(8000.0, samplerate / 2 - 100)
        self.edges = np.geomspace(lo, hi, self.BANDS + 1)
        self.reset()

    def reset(self) -> None:
        self.long: np.ndarray | None = None
        self.short: np.ndarray | None = None
        self.n = 0
        self.over_since: float | None = None
        self.last_distance = 0.0

    def profile(self, x: np.ndarray) -> np.ndarray | None:
        if len(x) < 2048:
            return None
        n = 4096
        frames = len(x) // n
        if frames == 0:
            return None
        x = x[: frames * n].reshape(frames, n) * np.hanning(n)
        spec = np.mean(np.abs(np.fft.rfft(x, axis=1)) ** 2, axis=0)
        freqs = np.fft.rfftfreq(n, 1.0 / self.samplerate)
        idx = np.digitize(freqs, self.edges) - 1
        bands = np.array([spec[idx == b].sum() for b in range(self.BANDS)])
        db = 10 * np.log10(bands + 1e-12)
        return db - db.mean()

    def update(self, x: np.ndarray, now: float, loud: bool) -> bool:
        """Devuelve True si detecta un cambio sostenido."""
        if not loud:
            self.over_since = None
            return False
        p = self.profile(x)
        if p is None:
            return False
        self.n += 1
        if self.long is None:
            self.long = p.copy()
            self.short = p.copy()
            return False
        self.short = 0.6 * self.short + 0.4 * p
        warm = self.n > 40  # ~8 s con tick de 0.2 s
        dist = float(np.sqrt(np.mean((self.short - self.long) ** 2)))
        self.last_distance = dist
        # El perfil largo se adapta lentamente (≈ 20–30 s).
        self.long = 0.985 * self.long + 0.015 * p
        if not warm:
            return False
        # Tiene que sostenerse: un golpe o un acorde distinto no alcanza.
        if dist <= self._threshold:
            self.over_since = None
            return False
        if self.over_since is None:
            self.over_since = now
        return now - self.over_since >= self.SUSTAIN_SECONDS

    _threshold = 4.5
    SUSTAIN_SECONDS = 2.0


class Engine:
    def __init__(
        self,
        cfg: EngineConfig,
        buffer: RingBuffer,
        recognizer: Recognizer,
        *,
        fallback: Recognizer | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_event: Callable[[str, dict], None] | None = None,
    ):
        self.cfg = cfg
        self.buffer = buffer
        self.recognizer = recognizer
        # Respaldo pago (AudD): solo mientras Shazam bloquea, y con cuidado.
        self.fallback = fallback
        self.fallback_last = -math.inf
        self.fallback_off_until = -math.inf
        # Qué pasó con AudD, para el indicador: "asking" | "match" | "miss" | "off"
        self.fallback_state: str | None = None
        self.fallback_misses = 0  # "no lo conozco" seguidos de AudD
        self.fallback_times: list[float] = []  # consultas a AudD en la última hora
        self.fallback_state_at = -math.inf
        self.clock = clock
        self.on_event = on_event or (lambda kind, data: None)

        self.status = "idle"  # idle | listening | playing
        self.current: Track | None = None
        self.anchor: float | None = None  # reloj en el que el tema estaba en 0:00
        self.matched_at: float | None = None

        self.in_sound = False
        self.quiet_since: float | None = None
        self.session: Session | None = None
        self._session_counter = 0
        self._attempt_counter = 0
        self.inflight: dict[int, Attempt] = {}
        self.last_request = -math.inf
        self.backoff_until = -math.inf
        self.next_verify = math.inf
        self.verify_misses = 0
        self.pending_switch: tuple[str, int] | None = None
        self.pending_track: Track | None = None
        self.end_session_started_for: str | None = None
        self.last_change_trigger = -math.inf
        self.level_db = -120.0
        # Volumen típico de la música que está sonando (para silencio relativo)
        # y nivel del ruido de fondo en reposo (para detectar que arranca algo).
        self.music_ref: float | None = None
        self.ambient_ref: float | None = None
        self.rise_since: float | None = None
        # Piso de ruido de la habitación. Se aprende solo en reposo (sin música
        # ni búsqueda): con música sonando únicamente puede bajar. Mientras no
        # se conozca, no se usa el silencio relativo.
        self.floor_db: float | None = None
        self.last_confirmed: float | None = None
        # Pedidos a Shazam: espera ante límites (se duplica si insiste) y
        # verificaciones que se espacian mientras el tema se sigue confirmando.
        self.rate_backoff = cfg.rate_limit_backoff
        self.last_limited = float("-inf")
        self.tokens = float(cfg.request_burst)
        self.tokens_at = clock()
        # Respuestas reales "no lo conozco" desde la última confirmación del
        # tema en pantalla (el tiempo bloqueado por Shazam no cuenta).
        self.misses_since_confirm = 0
        self.verify_streak = 0
        self.last_change_dist = 0.0
        self.next_probe = math.inf
        # Última respuesta de Shazam, para que la pantalla diga qué pasa.
        # "match" | "miss" | "doubtful" | "limited" | "error"
        self.last_result: str | None = None
        self.last_result_at: float | None = None
        self.consecutive_misses = 0

        self.change = ChangeDetector(buffer.samplerate)
        self.change._threshold = cfg.change_threshold
        self.stats = {"requests": 0, "matches": 0, "misses": 0, "errors": 0}
        self._max_skew = cfg.max_skew if cfg.max_skew else None

    # ------------------------------------------------------------------ estado
    def position(self) -> float | None:
        if self.anchor is None:
            return None
        return self.clock() - self.anchor

    def shazam_info(self) -> dict:
        """Estado de las consultas a Shazam, para el indicador de la pantalla."""
        now = self.clock()
        return {
            "result": self.last_result,
            "ago": None if self.last_result_at is None else round(now - self.last_result_at, 1),
            "retry_in": max(0, math.ceil(self.backoff_until - now)) if self.backoff_until > now else 0,
            "misses": self.consecutive_misses,
            "attempts": self.session.attempts if self.session else 0,
            "in_sound": self.in_sound,
            "fallback": self._fallback_info(now),
            "source": self.current.source if self.current else None,
        }

    def _fallback_info(self, now: float) -> str | None:
        if self.fallback is None:
            return None
        if now < self.fallback_off_until:
            return "off"
        available = getattr(self.fallback, "available", None)
        if available is not None and not available():
            return "off"
        if any(a.fallback for a in self.inflight.values()):
            return "asking"
        if self.fallback_state in ("miss", "match") and now - self.fallback_state_at < 90:
            return self.fallback_state
        return "ready"

    def _note_result(self, result: str) -> None:
        self.last_result = result
        self.last_result_at = self.clock()
        if result == "match":
            self.consecutive_misses = 0
        elif result in ("miss", "doubtful"):
            self.consecutive_misses += 1

    def snapshot(self) -> dict:
        return {
            "shazam": self.shazam_info(),
            "status": self.status,
            "track": self.current.to_dict() if self.current else None,
            "position": self.position(),
            "duration": self.current.duration if self.current else None,
            "searching": self.session is not None,
            "level_db": round(self.level_db, 1),
        }

    def _emit(self, kind: str, **extra) -> None:
        data = self.snapshot()
        data.update(extra)
        self.on_event(kind, data)

    # -------------------------------------------------------------- bucle
    async def run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("error en tick")
            await asyncio.sleep(self.cfg.tick_seconds)

    def tick(self) -> None:
        cfg = self.cfg
        now = self.clock()
        level = self.level_db = self.buffer.level_db(0.4)
        if self.status == "idle" and self.session is None:
            if self.floor_db is None or level < self.floor_db:
                self.floor_db = level
            elif level - self.floor_db < 3.0:
                self.floor_db += 0.05 * (level - self.floor_db)
        elif self.floor_db is not None and level < self.floor_db:
            self.floor_db = level
        loud = level > cfg.silence_db
        # Silencio relativo: con un tema sonando, si el nivel cae mucho respecto
        # de la música y queda cerca del ruido de fondo, es silencio aunque ese
        # ruido supere silence_db.
        if (
            self.status == "playing"
            and self.music_ref is not None
            and self.floor_db is not None
            and level < self.music_ref - cfg.relative_drop_db
            and level < self.floor_db + cfg.floor_margin_db
        ):
            loud = False

        # --- sonido / silencio
        if loud:
            self.quiet_since = None
            if not self.in_sound:
                self.in_sound = True
                self.rise_since = None
                log.info("Sonido detectado (%.1f dBFS)", level)
                self._start_session(now, "onset")
            elif self.status == "playing":
                if self.music_ref is not None:
                    self.music_ref += 0.02 * (level - self.music_ref)  # ~10 s
            else:
                self._track_ambient(now, level)
        else:
            self.rise_since = None
            if self.quiet_since is None:
                self.quiet_since = now
            quiet = now - self.quiet_since
            if self.in_sound and quiet >= cfg.gap_seconds:
                self.in_sound = False
                log.info("Silencio (fin de tema / pausa)")
                self.session = None  # lo que estaba buscando ya terminó
                if self.status == "playing":
                    self._emit("gap")
            if quiet >= cfg.idle_after and self.status != "idle":
                self._go_idle()

        # --- buscando hace mucho sin reconocer nada
        if (
            self.session is not None
            and now - self.session.start >= cfg.give_up_after
            and self.session.misses >= cfg.give_up_misses
        ):
            if self.status == "playing":
                # El tema puede seguir sonando (parte que Shazam no reconoce):
                # dejar de buscar, pero NO sacarlo de pantalla por esto.
                log.info("No pude confirmar el tema (%.0fs); lo sigo mostrando", now - self.session.start)
                self.session = None
            else:
                log.info("No reconozco lo que suena (%.0fs buscando); vuelvo al reloj", now - self.session.start)
                self._go_idle()

        # --- tema en pantalla que ya no se confirma y sin silencio de por medio
        if self.status == "playing" and self.in_sound and self.last_confirmed is not None:
            unconfirmed = now - self.last_confirmed
            pos = self.position()
            dur = self.current.duration if self.current else None
            past_end = dur is not None and pos is not None and pos > dur + 30.0
            misses = self.misses_since_confirm
            if (past_end and unconfirmed > 30.0 and misses >= 2) or (unconfirmed > cfg.lost_after and misses >= 3):
                log.info("El tema ya no se confirma (%.0fs); vuelvo al reloj", unconfirmed)
                self._go_idle()

        # --- con tema identificado: anticipar fin, detectar cambios, verificar
        if self.status == "playing" and self.in_sound and self.session is None:
            pos = self.position()
            dur = self.current.duration if self.current else None
            if (
                dur
                and pos is not None
                and pos >= dur + 0.25  # justo después: la ventana no mezcla temas
                and self.end_session_started_for != self.current.key
            ):
                self.end_session_started_for = self.current.key
                self._start_session(now, "predicted-end")
            elif cfg.change_detection and self.change.update(self.buffer.latest(2.0), now, loud):
                if now - self.last_change_trigger >= cfg.change_cooldown:
                    self.last_change_trigger = now
                    self.last_change_dist = self.change.last_distance
                    log.info("Cambio de timbre detectado (dist=%.2f)", self.change.last_distance)
                    self._start_session(now, "change")
            elif now >= self.next_verify and not self.inflight:
                # Se espacia mientras el tema se sigue confirmando, pero nunca
                # más de verify_max_every: si el cambio de tema no se oyó (sin
                # silencio claro), esta es la red de seguridad.
                every = min(cfg.verify_every * min(4, 2**self.verify_streak), max(cfg.verify_every, cfg.verify_max_every))
                self.next_verify = now + every
                self._launch(now, "verify", cfg.verify_window)

        # --- en reposo pero sigue sonando algo que no es el ruido de fondo
        #     (p.ej. un tema que Shazam no reconoció y después otro): reintentar
        if self.status == "idle" and self.session is None and self.in_sound and now >= self.next_probe:
            self.next_probe = now + cfg.idle_probe_every
            if self.floor_db is None or level > self.floor_db + cfg.floor_margin_db + 4.0:
                use_fb = now < self.backoff_until and self._fallback_ok(now, cfg.fallback_probe_every)
                if self._launch(now, "probe", cfg.max_window - 2.0, fallback=use_fb):
                    log.info("Sigue sonando algo (%.1f dBFS); vuelvo a intentar", level)
                else:
                    self.next_probe = now + 2.0

        # --- intentos programados de la sesión activa
        s = self.session
        if (
            s is not None
            and s.fallback_used < cfg.fallback_per_session
            and now < self.backoff_until
            and now - s.start >= cfg.fallback_after
            and self._fallback_ok(now)
        ):
            # Shazam bloqueado y buscando un tema: una consulta a AudD.
            s.fallback_used += 1
            self._launch(now, "session", min(max(now - s.start, cfg.min_window), cfg.max_window), fallback=True)
        if s is not None and s.due and now >= s.due[0]:
            if self._can_request(now):
                s.due.pop(0)
                window = min(max(now - s.start, cfg.min_window), cfg.max_window)
                self._launch(now, "session", window)
                if not s.due:
                    elapsed = now - s.start
                    step = cfg.slow_retry_every if elapsed >= cfg.slow_retry_after else cfg.retry_every
                    s.due.append(now + step)

    # --------------------------------------------------------- sesiones
    def _track_ambient(self, now: float, level: float) -> None:
        """Sin tema en pantalla y con "sonido" constante (ruido de la
        habitación, por encima de silence_db): aprender ese nivel de fondo y
        empezar a buscar solo cuando sube claramente (arrancó la música)."""
        if self.ambient_ref is None:
            self.ambient_ref = level
            return
        if level > self.ambient_ref + self.cfg.onset_rise_db:
            if self.rise_since is None:
                self.rise_since = now
            elif now - self.rise_since >= 1.0:
                start = self.rise_since
                self.rise_since = None
                self.ambient_ref = level
                # Si ya está buscando, no reiniciar: la música con dinámica
                # (sube y baja) reiniciaba la búsqueda una y otra vez.
                if self.session is None:
                    log.info("Subió el nivel (%.1f → %.1f dBFS)", self.ambient_ref, level)
                    self._start_session(now, "level-rise", start=start)
            return
        self.rise_since = None
        # Baja rápido, sube despacio: sigue al piso de ruido.
        alpha = 0.2 if level < self.ambient_ref else 0.02
        self.ambient_ref += alpha * (level - self.ambient_ref)

    def _start_session(self, now: float, reason: str, start: float | None = None) -> None:
        self._session_counter += 1
        start = now if start is None else start
        self.session = Session(
            id=self._session_counter,
            start=start,
            reason=reason,
            due=[max(now, start + t) for t in self.cfg.attempt_at],
        )
        if self.status == "idle":
            self.status = "listening"
        log.info("Buscando tema (%s)", reason)
        self._emit("searching", reason=reason)

    def _go_idle(self) -> None:
        log.info("Reposo")
        self.status = "idle"
        self.session = None
        # El tema sale de pantalla (queda en el historial).
        self.current = None
        self.anchor = None
        self.music_ref = None
        self.last_confirmed = None
        self.next_verify = math.inf
        self.verify_misses = 0
        self.pending_switch = None
        self.pending_track = None
        # Si lo que se oye ahora es ruido de fondo por encima de silence_db,
        # tomarlo como base: no buscar hasta que el nivel suba (evita consultar
        # a Shazam una y otra vez con el ruido de la habitación).
        self.rise_since = None
        self.next_probe = self.clock() + 15.0
        if self.level_db > self.cfg.silence_db:
            self.in_sound = True
            self.ambient_ref = self.level_db
        else:
            self.ambient_ref = None
        self._emit("idle")

    # --------------------------------------------------------- pedidos
    def _refill(self, now: float) -> None:
        if now < self.tokens_at:
            return
        rate = self.cfg.requests_per_minute / 60.0
        self.tokens = min(float(self.cfg.request_burst), self.tokens + (now - self.tokens_at) * rate)
        self.tokens_at = now

    def _can_request(self, now: float) -> bool:
        self._refill(now)
        return (
            len(self.inflight) < self.cfg.max_inflight
            and now - self.last_request >= self.cfg.min_request_interval
            and now >= self.backoff_until
            and now >= getattr(self.recognizer, "not_before", -math.inf)
            and self.tokens >= 1.0
        )

    def _fallback_ok(self, now: float, interval: float | None = None) -> bool:
        fb = self.fallback
        if fb is None or now < self.fallback_off_until:
            return False
        if len(self.inflight) >= self.cfg.max_inflight:
            return False
        if now - self.fallback_last < (interval if interval is not None else self.cfg.fallback_min_interval):
            return False
        self.fallback_times = [t for t in self.fallback_times if now - t < 3600.0]
        if len(self.fallback_times) >= self.cfg.fallback_per_hour:
            return False
        available = getattr(fb, "available", None)
        return available is None or available()

    def _launch(self, now: float, kind: str, window: float, fallback: bool = False) -> bool:
        if fallback:
            if not self._fallback_ok(now):
                return False
        elif not self._can_request(now):
            return False
        samples = self.buffer.latest(window)
        if len(samples) < self.buffer.samplerate * 1.0:
            return False
        real_window = len(samples) / self.buffer.samplerate
        self._attempt_counter += 1
        att = Attempt(
            id=self._attempt_counter,
            kind=kind,
            session=self.session.id if (self.session and kind == "session") else 0,
            window=real_window,
            sample_start=now - real_window,
            started=now,
            fallback=fallback,
        )
        if self.session and kind == "session":
            self.session.attempts += 1
        if fallback:
            self.fallback_last = now
            self.fallback_times.append(now)
            self.stats["fallback"] = self.stats.get("fallback", 0) + 1
        else:
            self.last_request = now
            self.tokens -= 1.0
            self.stats["requests"] += 1
        wav = to_wav_bytes(samples, self.buffer.samplerate)
        att.task = asyncio.ensure_future(self._run_attempt(att, wav))
        self.inflight[att.id] = att
        log.debug("Intento #%d (%s, %.1fs de audio)", att.id, kind, real_window)
        return True

    async def _run_attempt(self, att: Attempt, wav: bytes) -> None:
        match: Match | None = None
        error: Exception | None = None
        try:
            if att.fallback:
                match = await self.fallback.recognize(wav)
            else:
                match = await self.recognizer.recognize(wav)
        except AudDUnavailable as e:
            error = e
            self.fallback_off_until = self.clock() + 3600.0
            self.fallback_state, self.fallback_state_at = "off", self.clock()
            log.warning("%s; no uso AudD por una hora", e)
        except RateLimited as e:
            error = e
            self._note_result("limited")
            self._on_rate_limited()
        except Exception as e:  # noqa: BLE001
            error = e
            self._note_result("error")
            log.warning("Intento #%d falló: %s", att.id, e)
        finally:
            self.inflight.pop(att.id, None)
        if error is not None:
            self.stats["errors"] += 1
            return
        if att.fallback:
            self.fallback_state, self.fallback_state_at = ("match" if match else "miss"), self.clock()
            self.fallback_misses = 0 if match else self.fallback_misses + 1
            if self.fallback_misses >= self.cfg.fallback_pause_after_misses:
                # Ni Shazam ni AudD lo conocen: probablemente no es música
                # (tele, charla). No gastar consultas pagas por un rato.
                self.fallback_misses = 0
                self.fallback_off_until = self.clock() + self.cfg.fallback_pause
                log.info("AudD no reconoce lo que suena; no lo consulto por %.0f min", self.cfg.fallback_pause / 60)
            log.info("AudD (intento #%d) → %s", att.id, f"{match.track.artist} — {match.track.title}" if match else "no lo reconoce")
        # Shazam responde: bajar la espera a la mitad por cada 5 min sin bloqueos.
        now = self.clock()
        if not att.fallback and now - self.last_limited >= 300.0 and self.rate_backoff > self.cfg.rate_limit_backoff:
            self.rate_backoff = max(self.cfg.rate_limit_backoff, self.rate_backoff / 2)
            self.last_limited = now
        doubtful = False
        if match is not None and self._max_skew is not None and match.skew > self._max_skew:
            log.info("Descarto coincidencia dudosa: %s (skew %.3f)", match.track.title, match.skew)
            match = None
            doubtful = True
        self._note_result("match" if match is not None else ("doubtful" if doubtful else "miss"))
        took = self.clock() - att.started
        if match is None:
            self.stats["misses"] += 1
            log.debug("Intento #%d sin resultado (%.1fs)", att.id, took)
        else:
            self.stats["matches"] += 1
            log.info("Intento #%d (%s, %.1fs audio) → %s — %s en %.2fs", att.id, att.kind, att.window, match.track.artist, match.track.title, took)
        self._handle_result(att, match)

    def _on_rate_limited(self) -> None:
        now = self.clock()
        if now < self.backoff_until:
            return  # otro pedido en vuelo ya disparó esta espera
        if now - self.last_limited > 3600.0:
            # Hace más de una hora que Shazam no bloquea (p.ej. pasó la noche):
            # empezar de nuevo con la espera corta.
            self.rate_backoff = self.cfg.rate_limit_backoff
        wait = self.rate_backoff
        # Segundo bloqueo seguido: rehacer la conexión con Shazam (reiniciar
        # la app lo destrabó en la práctica).
        reset = getattr(self.recognizer, "reset", None)
        if wait > self.cfg.rate_limit_backoff and reset is not None:
            log.info("Rehago la conexión con Shazam")
            self.stats["resets"] = self.stats.get("resets", 0) + 1
            asyncio.ensure_future(reset())
        self.last_limited = now
        self.backoff_until = now + wait
        self.rate_backoff = min(self.rate_backoff * 2, self.cfg.rate_limit_max)
        # Al terminar la espera: una consulta enseguida y después de a poco.
        self.tokens = 1.0
        self.tokens_at = self.backoff_until
        log.warning("Shazam limitó los pedidos; espero %.0fs", wait)

    def _handle_result(self, att: Attempt, match: Match | None) -> None:
        now = self.clock()
        same = match is not None and self.current is not None and same_song(match.track, self.current)

        if match is None:
            if self.session is not None and att.kind == "session" and att.session == self.session.id:
                self.session.misses += 1
            if self.status == "playing":
                self.misses_since_confirm += 1
            if att.kind == "verify" and self.status == "playing" and self.in_sound:
                self.verify_streak = 0
                self.verify_misses += 1
                # Confirmar rápido en vez de esperar otra vuelta completa.
                self.next_verify = min(self.next_verify, self.clock() + 8.0)
                if self.verify_misses >= 2 and self.session is None:
                    self.verify_misses = 0
                    self._start_session(now, "verify-miss")
            return

        if same:
            if self.current.source != "shazam" and match.track.source == "shazam":
                # Shazam volvió y confirma el tema que encontró AudD: usar sus
                # datos (misma canción, no se agrega al historial de nuevo).
                match.track.duration = match.track.duration or self.current.duration
                self.current = match.track
                self._emit("track")
            pos_before = self.position()
            self._refresh_anchor(att, match)
            self.last_confirmed = now
            self.misses_since_confirm = 0
            dur = self.current.duration
            if dur is not None and pos_before is not None and pos_before > dur + 1.0:
                # Sigue sonando después del final previsto: la duración de
                # iTunes es de otra versión. No usarla.
                log.info("La duración (%.0fs) no coincide con esta versión; la ignoro", dur)
                self.current.duration = None
                self._emit("track")
            self.verify_misses = 0
            self.pending_switch = None
            self.pending_track = None
            if att.kind == "verify":
                self.verify_streak += 1
            if self.session is not None and att.kind == "session" and att.session == self.session.id:
                if self.session.reason == "change":
                    # Falsa alarma del detector con este tema: subirle el umbral.
                    new = max(self.change._threshold, self.last_change_dist + 1.0)
                    if new > self.change._threshold:
                        log.info("Mismo tema; umbral de cambio para este tema: %.1f", new)
                        self.change._threshold = new
                self.session = None  # resultó ser el mismo tema (p.ej. pasaje suave)
            if self.status != "playing":
                self.status = "playing"
                self._emit("track")
            return

        # Coincidencia con un tema distinto al actual.
        active_session = self.session is not None and att.kind == "session" and att.session == self.session.id
        key = match.track.key
        if active_session and self.pending_switch and self.session.reason == "verify-mismatch":
            # Hay un candidato de la verificación: aceptar solo si coincide.
            # Si dice otra cosa, uno de los dos se equivocó: el nuevo pasa a
            # ser el candidato y hace falta otra respuesta que coincida.
            if self.pending_switch[0] == key or (self.pending_track is not None and same_song(match.track, self.pending_track)):
                self._accept(att, match)
            else:
                log.info("No coincide con el candidato (%s); pido otra confirmación", self.pending_track.title if self.pending_track else "?")
                self.pending_switch = (key, 1)
                self.pending_track = match.track
            return
        if active_session or self.current is None:
            self._accept(att, match)
            return
        if att.kind == "verify":
            # Verificación dice "otro tema" sin silencio de por medio: pedimos
            # confirmación para evitar un falso positivo... salvo que el tema
            # actual ya tendría que estar terminando (duración conocida).
            pos = self.position()
            dur = self.current.duration if self.current else None
            if (self.pending_switch and self.pending_switch[0] == key) or (dur and pos is not None and pos >= dur - 30.0):
                self._accept(att, match)
            else:
                self.pending_track = match.track
                self.pending_switch = (key, 1)
                if self.session is None:
                    self._start_session(now, "verify-mismatch")
            return
        # Resultado de una sesión vieja (ya superada): ignorar.

    def _refresh_anchor(self, att: Attempt, match: Match) -> None:
        self.anchor = att.sample_start - match.offset

    def _accept(self, att: Attempt, match: Match) -> None:
        self.current = match.track
        self._refresh_anchor(att, match)
        self.matched_at = self.clock()
        self.status = "playing"
        self.session = None
        self.pending_switch = None
        self.pending_track = None
        self.verify_misses = 0
        self.end_session_started_for = None
        self.next_verify = self.clock() + self.cfg.verify_every
        self.change.reset()
        self.last_change_trigger = self.clock()
        self.music_ref = self.buffer.level_db(2.0)
        self.ambient_ref = None
        self.last_confirmed = self.clock()
        self.misses_since_confirm = 0
        self.verify_streak = 0
        self.change._threshold = self.cfg.change_threshold
        self.next_probe = math.inf
        self._emit("track", new=True)
        if match.track.duration is None:
            asyncio.ensure_future(self._enrich(match.track))

    async def _enrich(self, track: Track) -> None:
        try:
            dur = await self.recognizer.duration_for(track)
        except Exception:  # noqa: BLE001
            return
        if dur and self.current is track:
            track.duration = dur
            self._emit("track")

    async def drain(self) -> None:
        """Espera a que terminen los intentos en vuelo (para tests)."""
        while self.inflight:
            await asyncio.gather(*(a.task for a in list(self.inflight.values()) if a.task), return_exceptions=True)
