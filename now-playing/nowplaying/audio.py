"""Captura continua de audio a un buffer circular.

La clave de la velocidad: el micrófono NUNCA deja de grabar. Cuando hay que
reconocer, el audio ya está en memoria (incluido el que sonó antes de que
decidiéramos preguntar), así que no hay que "grabar 10 segundos y esperar".
"""

from __future__ import annotations

import io
import logging
import threading
import time
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)


class RingBuffer:
    """Buffer circular mono float32, thread-safe."""

    def __init__(self, samplerate: int, seconds: float, clock=time.monotonic):
        self.samplerate = samplerate
        self.size = int(samplerate * seconds)
        self._data = np.zeros(self.size, dtype=np.float32)
        self._write = 0  # total de muestras escritas
        self._lock = threading.Lock()
        self._clock = clock
        self.last_write_time: float | None = None

    @property
    def total_written(self) -> int:
        return self._write

    def write(self, samples: np.ndarray) -> None:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        n = len(samples)
        if n == 0:
            return
        if n >= self.size:
            samples = samples[-self.size :]
            n = self.size
        with self._lock:
            start = self._write % self.size
            end = start + n
            if end <= self.size:
                self._data[start:end] = samples
            else:
                first = self.size - start
                self._data[start:] = samples[:first]
                self._data[: n - first] = samples[first:]
            self._write += n
            self.last_write_time = self._clock()

    def latest(self, seconds: float) -> np.ndarray:
        """Últimos `seconds` segundos (o menos si todavía no hay tanto)."""
        with self._lock:
            n = min(int(seconds * self.samplerate), self.size, self._write)
            if n <= 0:
                return np.zeros(0, dtype=np.float32)
            end = self._write % self.size
            start = end - n
            if start >= 0:
                return self._data[start:end].copy()
            return np.concatenate((self._data[start:], self._data[:end]))

    def level_db(self, seconds: float = 0.4) -> float:
        x = self.latest(seconds)
        if len(x) == 0:
            return -120.0
        rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
        return 20.0 * np.log10(max(rms, 1e-6))


def to_wav_bytes(samples: np.ndarray, samplerate: int) -> bytes:
    """Mono PCM16 WAV, normalizado (los micrófonos baratos graban bajito)
    y sin componente DC / rumble del tocadiscos."""
    x = np.asarray(samples, dtype=np.float64)
    if len(x):
        x = x - np.mean(x)
        # Pasa-altos de 1er orden ~60 Hz para sacar rumble/zumbido grave.
        alpha = np.exp(-2 * np.pi * 60 / samplerate)
        y = _highpass(x, alpha)
        peak = np.max(np.abs(y))
        if peak > 1e-5:
            y = y * (0.89 / peak)  # ~ -1 dBFS
        x = y
    pcm = np.clip(x * 32767.0, -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(samplerate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _highpass(x: np.ndarray, alpha: float) -> np.ndarray:
    # Ideal: IIR de 1er orden con scipy. Sin scipy: restar una media móvil
    # (O(n) con cumsum), que es un pasa-altos suave y alcanza para esto.
    try:
        from scipy.signal import lfilter  # type: ignore

        return lfilter([alpha, -alpha], [1.0, -alpha], x)
    except ImportError:
        pass
    win = max(1, int(1 / (1 - alpha)))
    c = np.cumsum(np.concatenate(([0.0], x)))
    half = win // 2
    lo = np.clip(np.arange(len(x)) - half, 0, len(x))
    hi = np.clip(np.arange(len(x)) + half + 1, 0, len(x))
    return x - (c[hi] - c[lo]) / (hi - lo)


class MicCapture:
    """Lee del micrófono con sounddevice y escribe al RingBuffer.

    El micrófono se abre en un hilo aparte que lo vigila: si no se puede abrir
    (p.ej. al arrancar la Pi, antes de que esté listo el sistema de audio) o
    deja de llegar audio, lo reabre solo. Así la pantalla nunca se cuelga
    esperando al micrófono."""

    STALE_SECONDS = 5.0
    RETRY_SECONDS = 3.0

    def __init__(self, buffer: RingBuffer, device=None, channels: int = 1, block_seconds: float = 0.1):
        self.buffer = buffer
        self.device = device
        self.channels = channels
        self.block = int(buffer.samplerate * block_seconds)
        self._stream = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.ok = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._supervise, name="mic", daemon=True)
        self._thread.start()

    def _open(self) -> None:
        import sounddevice as sd

        def callback(indata, frames, time_info, status):
            if status:
                log.debug("audio status: %s", status)
            mono = indata.mean(axis=1) if indata.shape[1] > 1 else indata[:, 0]
            self.buffer.write(mono)

        stream = sd.InputStream(
            device=self.device,
            channels=self.channels,
            samplerate=self.buffer.samplerate,
            blocksize=self.block,
            dtype="float32",
            callback=callback,
        )
        stream.start()
        self._stream = stream
        log.info("Micrófono abierto: %s @ %d Hz", self.device or "default", self.buffer.samplerate)

    def _close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.abort()
                stream.close()
            except Exception as e:  # noqa: BLE001
                log.debug("cerrando micrófono: %s", e)

    def _reset_portaudio(self) -> None:
        # PortAudio arma la lista de dispositivos al iniciarse; si el sistema
        # de audio no estaba listo, hay que reiniciarlo para que lo vea.
        try:
            import sounddevice as sd

            sd._terminate()
            sd._initialize()
        except Exception as e:  # noqa: BLE001
            log.debug("reinicio de PortAudio: %s", e)

    def _supervise(self) -> None:
        failures = 0
        opened_at = time.monotonic()
        while not self._stop.is_set():
            if self._stream is None:
                try:
                    opened_at = time.monotonic()
                    self._open()
                    failures = 0
                except Exception as e:  # noqa: BLE001
                    failures += 1
                    self.ok = False
                    if failures == 1 or failures % 10 == 0:
                        log.warning("No se pudo abrir el micrófono (%s); reintento cada %.0fs", e, self.RETRY_SECONDS)
                    self._close()
                    self._reset_portaudio()
                    self._stop.wait(self.RETRY_SECONDS)
                    continue
            last = self.buffer.last_write_time
            stale = last is None or time.monotonic() - last > self.STALE_SECONDS
            if stale and time.monotonic() - opened_at > self.STALE_SECONDS:
                log.warning("El micrófono dejó de enviar audio; lo reabro")
                self.ok = False
                self._close()
                self._reset_portaudio()
                self._stop.wait(1.0)
                continue
            self.ok = not stale
            self._stop.wait(1.0)
        self._close()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)


class FileCapture:
    """Simula el micrófono reproduciendo un WAV en tiempo real (para probar
    sin hardware). Acepta WAV PCM16 mono o estéreo."""

    def __init__(self, buffer: RingBuffer, path: str | Path, loop: bool = False, block_seconds: float = 0.1):
        self.buffer = buffer
        with wave.open(str(path), "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("Sólo WAV PCM de 16 bits")
            raw = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            ch = w.getnchannels()
            rate = w.getframerate()
        if ch > 1:
            raw = raw.reshape(-1, ch).mean(axis=1)
        if rate != buffer.samplerate:
            idx = np.arange(0, len(raw), rate / buffer.samplerate)
            raw = np.interp(idx, np.arange(len(raw)), raw).astype(np.float32)
        self.samples = raw
        self.loop = loop
        self.block = int(buffer.samplerate * block_seconds)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        pos = 0
        period = self.block / self.buffer.samplerate
        next_t = time.monotonic()
        while not self._stop.is_set():
            chunk = self.samples[pos : pos + self.block]
            if len(chunk) < self.block:
                if self.loop:
                    pos = 0
                    continue
                chunk = np.zeros(self.block, dtype=np.float32)  # silencio al terminar
            else:
                pos += self.block
            self.buffer.write(chunk)
            next_t += period
            time.sleep(max(0.0, next_t - time.monotonic()))
