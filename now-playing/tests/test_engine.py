"""Tests del motor con reloj simulado y un Shazam falso.

El Shazam falso "conoce" una línea de tiempo de temas y sólo reconoce si
la muestra tiene al menos `need` segundos del mismo tema.
"""

import asyncio
import io
import wave

import numpy as np
import pytest

from nowplaying.audio import RingBuffer
from nowplaying.config import EngineConfig
from nowplaying.engine import Engine
from nowplaying.recognizer import Match, RateLimited, Track

SR = 8000
TICK = 0.2


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeShazam:
    def __init__(self, clock, timeline, need=3.0, latency=0.8, durations=None):
        """timeline: lista de (inicio, fin, key|None) en tiempo de reloj."""
        self.clock = clock
        self.timeline = timeline
        self.need = need
        self.latency = latency
        self.calls = []
        self.durations = durations or {}
        self.rate_limit_next = 0
        self.rate_limit_windows = []  # [(desde, hasta)]: Shazam responde 429

    def song_at(self, t):
        for start, end, key, *_ in self.timeline:
            if start <= t < end:
                return key, start
        return None, None

    def amp_at(self, t, default):
        for start, end, key, *rest in self.timeline:
            if start <= t < end:
                return rest[0] if rest else default
        return None

    async def recognize(self, wav):
        now = self.clock()
        with wave.open(io.BytesIO(wav)) as w:
            window = w.getnframes() / w.getframerate()
        self.calls.append((now, window))
        start = now - window
        if self.rate_limit_next:
            self.rate_limit_next -= 1
            raise RateLimited("429")
        if any(a <= now < b for a, b in self.rate_limit_windows):
            raise RateLimited("429")
        while self.clock() < now + self.latency:
            await asyncio.sleep(0)
        key, song_start = self.song_at(now - 0.01)
        if key is None or key == "?" or key.startswith("~"):
            return None
        usable = now - max(start, song_start)
        if usable < self.need - 1e-6:
            return None
        offset = max(0.0, start - song_start)
        return Match(track=Track(key=key, title=key.upper(), artist="X"), offset=offset)

    async def duration_for(self, track):
        return self.durations.get(track.key)


# Perfil de consultas "rápido" (el de antes): los tests de lógica no dependen
# del ritmo que tolera Shazam. Los valores por defecto se prueban aparte.
FAST = dict(attempt_at=(3.0, 5.0, 8.0, 12.0), verify_every=30.0, request_burst=3, requests_per_minute=4.0)


def make(timeline, cfg=None, ambient=0.0, music=0.2, **kw):
    clock = FakeClock()
    cfg = cfg or EngineConfig(tick_seconds=TICK, change_detection=False, **FAST)
    buf = RingBuffer(SR, 30, clock=clock)
    shz = FakeShazam(clock, timeline, **kw)
    events = []
    eng = Engine(cfg, buf, shz, clock=clock, on_event=lambda k, d: events.append((clock.t, k, d)))
    rng = np.random.default_rng(0)

    async def run_until(t_end):
        while clock.t < t_end:
            n = int(SR * TICK)
            amp = shz.amp_at(clock.t, music)
            if amp is None:
                amp = ambient  # ruido de la habitación
            chunk = (amp * rng.standard_normal(n)).astype(np.float32)
            buf.write(chunk)
            clock.t = round(clock.t + TICK, 6)
            eng.tick()
            for _ in range(5):
                await asyncio.sleep(0)

    return eng, shz, events, clock, run_until


def first_track_time(events, key):
    for t, kind, d in events:
        if kind == "track" and d.get("new") and d["track"]["key"] == key:
            return t
    return None


@pytest.mark.asyncio
async def test_recognizes_fast_after_onset():
    eng, shz, events, clock, run = make([(2.0, 300.0, "a")], need=3.0, latency=0.8)
    await run(20)
    t = first_track_time(events, "a")
    assert t is not None
    # Música desde t=2, primer intento a los 3 s con 3 s de audio + 0.8 s de red.
    assert t - 2.0 < 4.5, t - 2.0
    assert eng.status == "playing"


@pytest.mark.asyncio
async def test_overlapping_attempts_when_song_needs_more_audio():
    eng, shz, events, clock, run = make([(0.5, 300.0, "a")], need=7.5, latency=2.5)
    await run(20)
    t = first_track_time(events, "a")
    assert t is not None and t - 0.5 < 11.5
    # Con latencia alta hubo intentos en paralelo.
    starts = [c[0] for c in shz.calls]
    assert starts[1] - starts[0] < 2.5


@pytest.mark.asyncio
async def test_gap_between_tracks_triggers_new_recognition():
    tl = [(1.0, 60.0, "a"), (62.0, 300.0, "b")]
    eng, shz, events, clock, run = make(tl)
    await run(75)
    tb = first_track_time(events, "b")
    assert tb is not None and tb - 62.0 < 4.5
    assert eng.current.key == "b"


@pytest.mark.asyncio
async def test_predicted_end_catches_gapless_change():
    # Sin silencio entre temas; la duración de "a" se conoce por iTunes.
    tl = [(1.0, 41.0, "a"), (41.0, 300.0, "b")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, verify_every=300)
    eng, shz, events, clock, run = make(tl, cfg=cfg, durations={"a": 40.0})
    await run(55)
    tb = first_track_time(events, "b")
    assert tb is not None and tb - 41.0 < 7.0, tb


@pytest.mark.asyncio
async def test_verify_catches_gapless_change_without_duration():
    tl = [(1.0, 41.0, "a"), (41.0, 300.0, "b")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, verify_every=20)
    eng, shz, events, clock, run = make(tl, cfg=cfg)
    await run(90)
    tb = first_track_time(events, "b")
    assert tb is not None and tb - 41.0 < 30.0


@pytest.mark.asyncio
async def test_same_song_after_quiet_passage_does_not_duplicate():
    tl = [(1.0, 30.0, "a"), (32.0, 100.0, "a")]
    eng, shz, events, clock, run = make(tl)
    await run(45)
    new_tracks = [e for e in events if e[1] == "track" and e[2].get("new")]
    assert len(new_tracks) == 1


@pytest.mark.asyncio
async def test_goes_idle_after_long_silence():
    tl = [(1.0, 20.0, "a")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, idle_after=10)
    eng, shz, events, clock, run = make(tl, cfg=cfg)
    await run(35)
    assert eng.status == "idle"


@pytest.mark.asyncio
async def test_rate_limit_backs_off():
    tl = [(1.0, 300.0, "a")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, rate_limit_backoff=10)
    eng, shz, events, clock, run = make(tl, cfg=cfg)
    shz.rate_limit_next = 1
    await run(30)
    first, second = shz.calls[0][0], shz.calls[1][0]
    assert second - first >= 10
    assert eng.current and eng.current.key == "a"


@pytest.mark.asyncio
async def test_position_tracks_song_offset():
    tl = [(1.0, 300.0, "a")]
    eng, shz, events, clock, run = make(tl)
    await run(30)
    assert abs(eng.position() - (clock.t - 1.0)) < 0.5


def test_ringbuffer_wraps():
    rb = RingBuffer(10, 1.0)
    rb.write(np.arange(7, dtype=np.float32))
    rb.write(np.arange(7, 14, dtype=np.float32))
    assert list(rb.latest(1.0)) == list(range(4, 14))
    assert list(rb.latest(0.3)) == [11, 12, 13]


# --- Habitación ruidosa: el ruido de fondo (-40 dBFS) supera silence_db (-50).
NOISY = dict(ambient=0.01, music=0.2)  # ~ -40 dBFS y ~ -14 dBFS


@pytest.mark.asyncio
async def test_noisy_room_returns_to_clock_when_music_stops():
    eng, shz, events, clock, run = make([(1.0, 40.0, "a")], **NOISY)
    await run(40)
    assert eng.current and eng.current.key == "a"
    await run(60)
    assert eng.status == "idle", eng.status
    assert eng.current is None
    assert eng.snapshot()["track"] is None
    idle_at = next(t for t, k, d in events if k == "idle")
    assert idle_at - 40.0 < 12, idle_at


@pytest.mark.asyncio
async def test_noisy_room_does_not_spam_shazam_while_idle():
    eng, shz, events, clock, run = make([(1.0, 40.0, "a")], **NOISY)
    await run(60)
    calls_before = len(shz.calls)
    await run(300)
    assert len(shz.calls) - calls_before <= 1


@pytest.mark.asyncio
async def test_noisy_room_recognizes_music_when_it_starts_again():
    eng, shz, events, clock, run = make([(1.0, 40.0, "a"), (120.0, 400.0, "b")], **NOISY)
    await run(140)
    tb = first_track_time(events, "b")
    assert tb is not None and tb - 120.0 < 6, tb


@pytest.mark.asyncio
async def test_noisy_room_recognizes_first_song_after_start():
    # Arranca con la habitación ya ruidosa (sin silencio "real" nunca).
    eng, shz, events, clock, run = make([(30.0, 400.0, "a")], **NOISY)
    await run(45)
    ta = first_track_time(events, "a")
    assert ta is not None and ta - 30.0 < 6, ta


@pytest.mark.asyncio
async def test_unrecognizable_sound_drops_old_track():
    # Termina el tema y sigue un sonido fuerte que no es música conocida
    # (p.ej. la tele): al rato tiene que volver al reloj.
    # Sin duración conocida: lo saca a los lost_after (180 s) sin confirmar.
    tl = [(1.0, 40.0, "a"), (40.0, 400.0, "?")]
    eng, shz, events, clock, run = make(tl)
    await run(260)
    assert eng.current is None and eng.status == "idle"


@pytest.mark.asyncio
async def test_quiet_passage_keeps_track():
    # Pasaje muy suave (20 dB más bajo) de 4 s en medio del tema: no tiene que
    # pasar al reloj ni "reconocer" un tema nuevo.
    tl = [(1.0, 30.0, "a", 0.2), (30.0, 34.0, "a", 0.02), (34.0, 300.0, "a", 0.2)]
    eng, shz, events, clock, run = make(tl, **NOISY)
    await run(60)
    assert eng.status == "playing" and eng.current.key == "a"
    assert not any(k == "idle" for _, k, _ in events)
    assert len([1 for _, k, d in events if k == "track" and d.get("new")]) == 1


@pytest.mark.asyncio
async def test_long_soft_passage_keeps_track():
    # 12 s muy suaves (26 dB bajo la música pero 12 dB sobre el ruido de la
    # habitación): sigue siendo el tema, no tiene que ir al reloj.
    tl = [(1.0, 30.0, "a", 0.2), (30.0, 42.0, "a", 0.04), (42.0, 300.0, "a", 0.2)]
    eng, shz, events, clock, run = make(tl, **NOISY)
    await run(60)
    assert not any(k == "idle" for _, k, _ in events)
    assert eng.status == "playing" and eng.current.key == "a"


# --- El tema sigue sonando: nunca pasar al reloj en medio del tema.


@pytest.mark.asyncio
async def test_shazam_failing_mid_song_keeps_track():
    # Del segundo 30 al 120 Shazam no reconoce el tema (parte instrumental,
    # versión en vivo, ruido del vinilo...) pero sigue sonando igual de fuerte.
    tl = [(1.0, 30.0, "a"), (30.0, 120.0, "?"), (120.0, 300.0, "a")]
    eng, shz, events, clock, run = make(tl, **NOISY)
    await run(160)
    assert not any(k == "idle" for _, k, _ in events), [(t, k) for t, k, _ in events if k == "idle"]
    assert eng.status == "playing" and eng.current.key == "a"


@pytest.mark.asyncio
async def test_soft_passage_after_long_playback_keeps_track():
    # 10 minutos de música sin pausas y después 12 s suaves (16 dB bajo la
    # música, pero 10 dB sobre el ruido de la habitación): sigue el tema.
    tl = [(1.0, 600.0, "a", 0.2), (600.0, 612.0, "a", 0.03), (612.0, 900.0, "a", 0.2)]
    eng, shz, events, clock, run = make(tl, **NOISY)
    await run(630)
    assert not any(k == "idle" for _, k, _ in events), [(t, k) for t, k, _ in events if k == "idle"]
    assert eng.status == "playing" and eng.current.key == "a"


@pytest.mark.asyncio
async def test_unrecognizable_after_song_with_known_duration_goes_idle():
    # Termina el tema (duración conocida) y sigue la tele sin pausa: al
    # pasar el final del tema sin confirmarlo, vuelve al reloj.
    tl = [(1.0, 41.0, "a"), (41.0, 400.0, "?")]
    eng, shz, events, clock, run = make(tl, durations={"a": 40.0})
    await run(120)
    assert eng.current is None and eng.status == "idle"


@pytest.mark.asyncio
async def test_wrong_itunes_duration_keeps_track():
    # iTunes dice 40 s (otra versión) pero el tema dura 100 s: al confirmar
    # que sigue sonando, se descarta la duración y el tema sigue en pantalla.
    tl = [(1.0, 101.0, "a"), (101.0, 400.0, "b")]
    eng, shz, events, clock, run = make(tl, durations={"a": 40.0})
    await run(100)
    assert not any(k == "idle" for _, k, _ in events)
    assert eng.status == "playing" and eng.current.key == "a"
    assert eng.current.duration is None



# --- Límite de pedidos de Shazam y reposo con música sonando.


@pytest.mark.asyncio
async def test_rate_limit_at_track_change_does_not_go_idle():
    # Termina "a" (duración conocida) y sigue "b" sin pausa, pero Shazam está
    # bloqueado justo ahí: el tiempo bloqueado no cuenta como "no reconozco".
    tl = [(1.0, 41.0, "a"), (41.0, 400.0, "b")]
    eng, shz, events, clock, run = make(tl, durations={"a": 40.0})
    shz.rate_limit_windows = [(38.0, 100.0)]
    await run(140)
    assert not any(k == "idle" for _, k, _ in events), [(t, k) for t, k, _ in events if k == "idle"]
    assert eng.current is not None and eng.current.key == "b"


@pytest.mark.asyncio
async def test_idle_with_music_still_playing_retries():
    # Primero suena algo que Shazam no conoce (pasa a reposo), y sigue otro
    # tema al mismo volumen, sin pausa ni subida de nivel: tiene que volver a
    # intentar solo y reconocerlo.
    tl = [(1.0, 60.0, "?"), (60.0, 400.0, "b")]
    eng, shz, events, clock, run = make(tl)
    await run(120)
    tb = first_track_time(events, "b")
    assert tb is not None and tb - 60.0 < 45, tb


@pytest.mark.asyncio
async def test_verify_requests_slow_down_while_track_keeps_confirming():
    # 10 minutos del mismo tema: las verificaciones se espacian (30→60→120 s).
    eng, shz, events, clock, run = make([(1.0, 700.0, "a")])
    await run(600)
    assert len(shz.calls) <= 10, len(shz.calls)
    assert eng.current.key == "a"



# --- Estado de Shazam para el indicador de la pantalla.


@pytest.mark.asyncio
async def test_shazam_info_reports_misses():
    eng, shz, events, clock, run = make([(1.0, 400.0, "?")])
    await run(12)
    z = eng.shazam_info()
    assert z["result"] == "miss" and z["misses"] >= 2 and z["attempts"] >= 2


@pytest.mark.asyncio
async def test_shazam_info_reports_rate_limit_countdown():
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, rate_limit_backoff=15.0, **FAST)
    eng, shz, events, clock, run = make([(1.0, 400.0, "a")], cfg=cfg)
    shz.rate_limit_windows = [(0.0, 10.0)]
    await run(5)
    z = eng.shazam_info()
    assert z["result"] == "limited" and 10 <= z["retry_in"] <= 20
    assert eng.snapshot()["shazam"]["result"] == "limited"
    await run(40)
    z = eng.shazam_info()
    assert z["result"] == "match" and z["retry_in"] == 0 and z["misses"] == 0


@pytest.mark.asyncio
async def test_shazam_info_reports_network_error():
    eng, shz, events, clock, run = make([(1.0, 400.0, "a")])

    async def boom(wav):
        raise OSError("Network is unreachable")

    shz.recognize = boom
    await run(6)
    assert eng.shazam_info()["result"] == "error"


# --- Del log real (Pat Metheny, 7/12): Shazam bloqueando y búsquedas que se
#     reiniciaban con cada subida de volumen.


def _calls_in_any_minute(calls):
    times = [t for t, _ in calls]
    return max((sum(1 for u in times if t <= u < t + 60) for t in times), default=0)


@pytest.mark.asyncio
async def test_volume_swings_do_not_restart_search_and_spam():
    # Música que Shazam no reconoce y cuyo volumen sube y baja 12 dB cada 4 s
    # (dinámica de jazz), sobre el ruido de una habitación.
    tl = []
    t = 1.0
    while t < 400:
        tl.append((t, t + 4.0, "?", 0.05 if int(t) % 8 < 4 else 0.2))
        t += 4.0
    eng, shz, events, clock, run = make(tl, **NOISY)
    await run(400)
    assert _calls_in_any_minute(shz.calls) <= 7, _calls_in_any_minute(shz.calls)


@pytest.mark.asyncio
async def test_blocked_by_shazam_does_not_give_up_without_answers():
    # Shazam bloqueado los primeros 150 s: sin ninguna respuesta real, no
    # tiene que "rendirse"; cuando vuelve a responder, reconoce el tema.
    eng, shz, events, clock, run = make([(1.0, 600.0, "a")])
    shz.rate_limit_windows = [(0.0, 150.0)]
    await run(300)
    assert eng.current is not None and eng.current.key == "a"
    assert not any(k == "idle" for _, k, _ in events), [(t, k) for t, k, _ in events if k == "idle"]


@pytest.mark.asyncio
async def test_blocked_while_playing_keeps_track():
    # Tema en pantalla, termina (duración conocida) y Shazam bloqueado 4 min:
    # sin respuestas, no se puede afirmar que el tema cambió; no ir al reloj.
    tl = [(1.0, 41.0, "a"), (41.0, 600.0, "b")]
    eng, shz, events, clock, run = make(tl, durations={"a": 40.0})
    shz.rate_limit_windows = [(38.0, 280.0)]
    await run(279)
    assert not any(k == "idle" for _, k, _ in events), [(t, k) for t, k, _ in events if k == "idle"]


@pytest.mark.asyncio
async def test_rate_limit_backoff_grows_and_does_not_reset_on_one_answer():
    eng, shz, events, clock, run = make([(1.0, 900.0, "?")])
    shz.rate_limit_windows = [(3.0, 5.0), (70.0, 100.0)]
    await run(5)
    first = eng.shazam_info()["retry_in"]
    await run(65)
    assert eng.stats["misses"] >= 1  # Shazam respondió entre medio
    await run(85)
    # tras una sola respuesta buena, la siguiente espera no vuelve al mínimo
    second = eng.shazam_info()["retry_in"]
    assert first >= 55 and second > first, (first, second)


@pytest.mark.asyncio
async def test_repeated_rate_limit_resets_shazam_connection():
    eng, shz, events, clock, run = make([(1.0, 900.0, "a")])
    resets = []

    async def reset():
        resets.append(clock())

    shz.reset = reset
    shz.rate_limit_windows = [(0.0, 100.0)]
    await run(30)
    assert resets == []  # un solo bloqueo: todavía no
    await run(200)
    assert len(resets) >= 1
    assert eng.current is not None and eng.current.key == "a"


# --- Respaldo AudD mientras Shazam bloquea.


class FakeAudD:
    """Reconoce como el Shazam falso pero con claves propias (como AudD)."""

    def __init__(self, shz, daily=25, fail=False):
        self.shz = shz
        self.calls = []
        self.daily = daily
        self.fail = fail

    def available(self):
        return len(self.calls) < self.daily

    async def recognize(self, wav):
        from nowplaying.audd import AudDUnavailable

        now = self.shz.clock()
        self.calls.append(now)
        if self.fail:
            raise AudDUnavailable("AudD: sin saldo")
        for _ in range(3):
            await asyncio.sleep(0)
        key, start = self.shz.song_at(now - 0.01)
        if key is None or key == "?" or key.startswith("~"):
            return None
        return Match(track=Track(key="audd:" + key, title=key.upper(), artist="X", source="audd"), offset=0.0)

    async def duration_for(self, track):
        return None


def make_fb(timeline, fail=False, **kw):
    eng, shz, events, clock, run = make(timeline, **kw)
    fb = FakeAudD(shz, fail=fail)
    eng.fallback = fb
    return eng, shz, fb, events, clock, run


@pytest.mark.asyncio
async def test_audd_recognizes_while_shazam_blocked_and_is_used_sparingly():
    tl = [(1.0, 300.0, "a"), (303.0, 600.0, "b")]
    eng, shz, fb, events, clock, run = make_fb(tl)
    shz.rate_limit_windows = [(0.0, 10_000.0)]
    await run(600)
    t_a = first_track_time(events, "audd:a")
    t_b = first_track_time(events, "audd:b")
    assert t_a is not None and t_a < 15, t_a
    assert t_b is not None and t_b < 320, t_b
    # Un tema por búsqueda: muy pocas consultas pagas en 10 minutos.
    assert len(fb.calls) <= 4, fb.calls


@pytest.mark.asyncio
async def test_audd_not_used_when_shazam_works():
    eng, shz, fb, events, clock, run = make_fb([(1.0, 300.0, "a")])
    await run(300)
    assert fb.calls == []
    assert eng.current.key == "a"


@pytest.mark.asyncio
async def test_shazam_confirms_audd_track_without_duplicate():
    eng, shz, fb, events, clock, run = make_fb([(1.0, 400.0, "a")])
    shz.rate_limit_windows = [(0.0, 60.0)]
    await run(300)
    news = [d["track"]["key"] for t, k, d in events if k == "track" and d.get("new")]
    assert news == ["audd:a"], news  # una sola entrada en el historial
    assert eng.current.source == "shazam" and eng.current.key == "a"
    assert not any(k == "idle" for _, k, _ in events)


@pytest.mark.asyncio
async def test_audd_failure_disables_it_for_a_while():
    eng, shz, fb, events, clock, run = make_fb([(1.0, 900.0, "?")], fail=True)
    shz.rate_limit_windows = [(0.0, 10_000.0)]
    await run(900)
    assert len(fb.calls) == 1


@pytest.mark.asyncio
async def test_audd_retries_in_same_search_after_a_miss():
    # Al principio AudD no lo reconoce (p.ej. la intro); después sí.
    tl = [(1.0, 20.0, "?"), (20.0, 400.0, "a")]
    eng, shz, fb, events, clock, run = make_fb(tl)
    shz.rate_limit_windows = [(0.0, 10_000.0)]
    await run(150)
    assert eng.current is not None and eng.current.key == "audd:a", fb.calls
    assert len(fb.calls) <= 2


@pytest.mark.asyncio
async def test_backoff_starts_short_again_after_a_quiet_hour():
    eng, shz, events, clock, run = make([(1.0, 300.0, "a"), (4000.0, 4300.0, "b")])
    shz.rate_limit_windows = [(0.0, 250.0), (4000.0, 4010.0)]
    await run(300)
    assert eng.rate_backoff > eng.cfg.rate_limit_backoff  # quedó alta
    await run(4012)
    assert 0 < eng.shazam_info()["retry_in"] <= eng.cfg.rate_limit_backoff


@pytest.mark.asyncio
async def test_audd_not_wasted_on_unrecognizable_sound():
    # Una hora de algo que nadie reconoce (tele/charla) con Shazam bloqueado.
    eng, shz, fb, events, clock, run = make_fb([(1.0, 3600.0, "?")], **NOISY)
    shz.rate_limit_windows = [(0.0, 100_000.0)]
    await run(3600)
    assert len(fb.calls) <= 4, fb.calls


@pytest.mark.asyncio
async def test_default_pace_recognizes_quickly_without_bursting():
    tl = [(1.0, 200.0, "a"), (203.0, 400.0, "b")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False)
    eng, shz, events, clock, run = make(tl, cfg=cfg)
    await run(400)
    assert first_track_time(events, "a") - 1.0 < 7.0
    assert first_track_time(events, "b") - 203.0 < 7.0
    assert _calls_in_any_minute(shz.calls) <= 3


@pytest.mark.asyncio
async def test_change_without_gap_or_duration_is_caught_by_capped_verify():
    # Sin silencio entre temas, sin duración y sin detector de timbre: la
    # verificación espaciada (tope 120 s) igual encuentra el tema nuevo.
    tl = [(1.0, 400.0, "a"), (400.0, 900.0, "b")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, verify_every=60.0)
    eng, shz, events, clock, run = make(tl, cfg=cfg)
    await run(900)
    tb = first_track_time(events, "b")
    assert tb is not None and tb - 400.0 < 140, tb


class WrongOnceShazam(FakeShazam):
    """Responde mal una vez (a la hora indicada), como el 'True Love' real."""

    def __init__(self, *a, wrong_at=(), **kw):
        super().__init__(*a, **kw)
        self.wrong_at = list(wrong_at)

    async def recognize(self, wav):
        now = self.clock()
        for i, (a, b) in enumerate(self.wrong_at):
            if a <= now < b:
                self.wrong_at.pop(i)
                self.calls.append((now, 0))
                return Match(track=Track(key="wrong", title="True Love", artist="Otro"), offset=10.0)
        return await super().recognize(wav)


@pytest.mark.asyncio
async def test_verify_mismatch_needs_agreement_before_switching():
    # "a" sin duración; a los 300 s empieza "b" sin silencio. La verificación
    # detecta "b"; la consulta de confirmación devuelve un tema equivocado:
    # no hay que mostrarlo, hay que esperar a que dos respuestas coincidan.
    tl = [(1.0, 300.0, "a"), (300.0, 900.0, "b")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, verify_every=60.0)
    clock = FakeClock()
    buf = RingBuffer(SR, 30, clock=clock)
    shz = WrongOnceShazam(clock, tl)
    events = []
    eng = Engine(cfg, buf, shz, clock=clock, on_event=lambda k, d: events.append((clock.t, k, d)))
    rng = np.random.default_rng(0)
    first_b = None
    while clock.t < 900:
        buf.write((0.2 * rng.standard_normal(int(SR * TICK))).astype(np.float32))
        clock.t = round(clock.t + TICK, 6)
        eng.tick()
        for _ in range(5):
            await asyncio.sleep(0)
        # Después de que la verificación vio "b", la próxima consulta miente.
        if first_b is None and eng.pending_switch and eng.pending_switch[0] == "b":
            first_b = clock.t
            shz.wrong_at = [(clock.t, clock.t + 1000)]
    shown = [d["track"]["key"] for t, k, d in events if k == "track" and d.get("new")]
    assert "wrong" not in shown, shown
    assert shown[-1] == "b", shown


@pytest.mark.asyncio
async def test_verify_mismatch_near_known_end_switches_at_once():
    tl = [(1.0, 200.0, "a"), (200.0, 900.0, "b")]
    cfg = EngineConfig(tick_seconds=TICK, change_detection=False, verify_every=60.0)
    # Duración declarada un poco más larga que la real: el fin previsto no
    # llega a disparar, pero la verificación cae cerca del final.
    eng, shz, events, clock, run = make(tl, cfg=cfg, durations={"a": 215.0})
    await run(400)
    news = [(t, d["track"]["key"]) for t, k, d in events if k == "track" and d.get("new")]
    tb = [t for t, k in news if k == "b"][0]
    assert tb - 200.0 < 130, news


# --- Detector local de música: sin música no se consulta.


class FakeDetector:
    """Dice "música" donde el timeline tiene un tema (o "?"), y "Speech"
    donde hay una clave que empieza con "~" (gente hablando, tele, ruidos)."""

    def __init__(self, shz, available=True):
        self.shz = shz
        self.available = available
        self.calls = 0

    async def analyze(self, samples, sr):
        self.calls += 1
        key, _ = self.shz.song_at(self.shz.clock() - 0.5)
        if key is None or key.startswith("~"):
            return 0.02, "Speech"
        return 0.9, "Music"


def make_det(timeline, **kw):
    eng, shz, events, clock, run = make(timeline, **kw)
    det = FakeDetector(shz)
    eng.detector = det
    return eng, shz, det, events, clock, run


@pytest.mark.asyncio
async def test_talking_never_queries_shazam():
    # Media hora de charla / tele en la habitación, con subidas de volumen.
    tl = [(k * 60.0 + 5.0, k * 60.0 + 35.0, "~talk", 0.2) for k in range(30)]
    eng, shz, det, events, clock, run = make_det(tl, **NOISY)
    await run(1800)
    assert shz.calls == [], shz.calls
    assert eng.status == "idle"
    assert det.calls > 0


@pytest.mark.asyncio
async def test_music_with_detector_still_recognized_fast():
    eng, shz, det, events, clock, run = make_det([(2.0, 300.0, "a")], need=3.0, latency=0.8)
    await run(20)
    t = first_track_time(events, "a")
    assert t is not None and t - 2.0 < 5.0, t


@pytest.mark.asyncio
async def test_talk_then_music_recognized():
    tl = [(2.0, 40.0, "~talk", 0.2), (40.0, 300.0, "a", 0.2)]
    eng, shz, det, events, clock, run = make_det(tl, **NOISY)
    await run(120)
    t = first_track_time(events, "a")
    assert t is not None and t - 40.0 < 40.0, t
    assert all(c[0] >= 40.0 for c in shz.calls), shz.calls


@pytest.mark.asyncio
async def test_no_verify_while_only_talk_after_track():
    # Termina el tema y sigue la tele sin silencio: no se gastan
    # verificaciones en la tele.
    tl = [(1.0, 100.0, "a"), (100.0, 1000.0, "~tv")]
    eng, shz, det, events, clock, run = make_det(tl)
    await run(1000)
    late = [c for c in shz.calls if c[0] > 110.0]
    assert late == [], late
    # y el tema sale de pantalla al rato
    assert eng.status == "idle" and eng.current is None
    idle_at = next(t for t, k, d in events if k == "idle" and t > 100.0)
    assert idle_at < 175.0, idle_at


@pytest.mark.asyncio
async def test_detector_unavailable_works_as_before():
    eng, shz, events, clock, run = make([(2.0, 300.0, "a")])
    eng.detector = FakeDetector(shz, available=False)
    await run(20)
    assert first_track_time(events, "a") is not None


@pytest.mark.asyncio
async def test_hear_info_for_display():
    tl = [(2.0, 30.0, "~talk", 0.2), (30.0, 300.0, "a", 0.2)]
    eng, shz, det, events, clock, run = make_det(tl, **NOISY)
    await run(20)
    assert eng.shazam_info()["hear"]["text"] == "voces"
    await run(40)
    h = eng.shazam_info()["hear"]
    assert h["text"] == "música" and h["music"]
    eng.detector = None
    assert eng.shazam_info()["hear"] is None
