import sys
import threading
import time
import types

import numpy as np

from nowplaying.audio import MicCapture, RingBuffer


def fake_sounddevice(fail_times, stop_after=None):
    state = {"opens": 0, "fails": fail_times}

    class InputStream:
        def __init__(self, callback, blocksize, **kw):
            if state["fails"] > 0:
                state["fails"] -= 1
                raise RuntimeError("PortAudio: device unavailable")
            state["opens"] += 1
            self.cb, self.block, self.n = callback, blocksize, state["opens"]
            self.running = False

        def start(self):
            self.running = True

            def run():
                sent = 0
                while self.running:
                    if stop_after and self.n == 1 and sent >= stop_after:
                        time.sleep(0.01)  # el stream "se cuelga": no manda más audio
                        continue
                    self.cb(np.full((self.block, 1), 0.1, np.float32), self.block, None, None)
                    sent += 1
                    time.sleep(0.01)

            threading.Thread(target=run, daemon=True).start()

        def abort(self):
            self.running = False

        def close(self):
            pass

    mod = types.SimpleNamespace(InputStream=InputStream, _terminate=lambda: None, _initialize=lambda: None)
    return mod, state


def test_mic_retries_until_audio_system_is_ready(monkeypatch):
    mod, state = fake_sounddevice(fail_times=2)
    monkeypatch.setitem(sys.modules, "sounddevice", mod)
    monkeypatch.setattr(MicCapture, "RETRY_SECONDS", 0.05)
    buf = RingBuffer(1000, 5)
    mic = MicCapture(buf)
    t0 = time.monotonic()
    mic.start()  # no bloquea
    assert time.monotonic() - t0 < 0.1
    deadline = time.monotonic() + 3
    while buf.total_written == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    mic.stop()
    assert buf.total_written > 0
    assert state["opens"] == 1


def test_mic_reopens_when_audio_stops(monkeypatch):
    mod, state = fake_sounddevice(fail_times=0, stop_after=5)
    monkeypatch.setitem(sys.modules, "sounddevice", mod)
    monkeypatch.setattr(MicCapture, "STALE_SECONDS", 0.3)
    buf = RingBuffer(1000, 5)
    mic = MicCapture(buf)
    mic.start()
    deadline = time.monotonic() + 5
    while state["opens"] < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    mic.stop()
    assert state["opens"] >= 2
