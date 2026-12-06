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

    def song_at(self, t):
        for start, end, key in self.timeline:
            if start <= t < end:
                return key, start
        return None, None

    async def recognize(self, wav):
        now = self.clock()
        with wave.open(io.BytesIO(wav)) as w:
            window = w.getnframes() / w.getframerate()
        self.calls.append((now, window))
        start = now - window
        if self.rate_limit_next:
            self.rate_limit_next -= 1
            raise RateLimited("429")
        while self.clock() < now + self.latency:
            await asyncio.sleep(0)
        key, song_start = self.song_at(now - 0.01)
        if key is None:
            return None
        usable = now - max(start, song_start)
        if usable < self.need - 1e-6:
            return None
        offset = max(0.0, start - song_start)
        return Match(track=Track(key=key, title=key.upper(), artist="X"), offset=offset)

    async def duration_for(self, track):
        return self.durations.get(track.key)


def make(timeline, cfg=None, **kw):
    clock = FakeClock()
    cfg = cfg or EngineConfig(tick_seconds=TICK, change_detection=False)
    buf = RingBuffer(SR, 30, clock=clock)
    shz = FakeShazam(clock, timeline, **kw)
    events = []
    eng = Engine(cfg, buf, shz, clock=clock, on_event=lambda k, d: events.append((clock.t, k, d)))
    rng = np.random.default_rng(0)

    async def run_until(t_end):
        while clock.t < t_end:
            key, _ = shz.song_at(clock.t)
            n = int(SR * TICK)
            chunk = (0.2 * rng.standard_normal(n)).astype(np.float32) if key else np.zeros(n, np.float32)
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
    assert tb is not None and tb - 41.0 < 5.0, tb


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
