"""Detector local de música: ¿lo que escucha el micrófono es música o es
ruido / voz / tele?

Usa YAMNet (Google, Apache-2.0), un modelo chico (4 MB) que clasifica audio
en 521 clases (Speech, Music, Guitar, Door, Dishes, Television...). Corre en
la Raspberry en pocos milisegundos por segundo de audio, sin internet.

Se usa para no gastar consultas de Shazam / AudD en ruido de la casa: solo se
pregunta cuando YAMNet dice que hay música.

Si falta el modelo o el runtime (ai-edge-litert / tflite-runtime), el
detector queda "no disponible" y la app funciona como antes.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

MODELS = Path(__file__).parent / "models"
DEFAULT_MODEL = MODELS / "yamnet.tflite"
DEFAULT_LABELS = MODELS / "yamnet_labels.txt"

SR = 16000
WINDOW = 15600  # 0.975 s, lo que pide el modelo

# Índices de YAMNet (clase 132 = "Music" .. 276 = "Scary music"): música,
# instrumentos y géneros.
MUSIC = slice(132, 277)
SPEECH = slice(0, 4)  # Speech, Child speech, Conversation, Narration


def _load_interpreter(path: str):
    try:
        from ai_edge_litert.interpreter import Interpreter
    except ImportError:
        try:
            from tflite_runtime.interpreter import Interpreter
        except ImportError:
            from tensorflow.lite import Interpreter  # type: ignore
    it = Interpreter(model_path=path, num_threads=1)
    it.allocate_tensors()
    return it


def resample(x: np.ndarray, sr_in: int, sr_out: int = SR) -> np.ndarray:
    """Remuestreo simple: promedio por bloques (antialias) + interpolación."""
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if sr_in == sr_out or len(x) == 0:
        return x
    ratio = sr_in / sr_out
    k = int(ratio)
    if k >= 2:
        # filtro paso bajo barato: media móvil de k muestras
        kernel = np.ones(k, dtype=np.float32) / k
        x = np.convolve(x, kernel, mode="same")
    n_out = int(len(x) / ratio)
    t = np.arange(n_out, dtype=np.float64) * ratio
    return np.interp(t, np.arange(len(x)), x).astype(np.float32)


class MusicDetector:
    """music_score(samples, sr) -> 0..1, o None si no hay modelo."""

    def __init__(self, model_path: str | Path | None = DEFAULT_MODEL,
                 labels_path: str | Path | None = DEFAULT_LABELS):
        self.available = False
        self._lock = threading.Lock()
        self._it = None
        self.labels: list[str] = []
        if not model_path:
            return
        path = Path(model_path).expanduser()
        if not path.exists():
            log.warning("Detector de música: falta el modelo %s; pregunto a "
                        "Shazam sin filtrar", path)
            return
        if labels_path and Path(labels_path).exists():
            self.labels = load_labels(labels_path)
        try:
            self._it = _load_interpreter(str(path))
        except Exception as e:  # runtime ausente o modelo roto
            log.warning("Detector de música no disponible (%s); pregunto a "
                        "Shazam sin filtrar. Instalar con: .venv/bin/pip "
                        "install -r requirements.txt", e)
            return
        self._in = self._it.get_input_details()[0]["index"]
        self._out = self._it.get_output_details()[0]["index"]
        self.available = True
        log.info("Detector de música local activo (YAMNet)")

    def scores(self, samples: np.ndarray, samplerate: int, hop: int = WINDOW // 2) -> np.ndarray | None:
        """Puntajes medios de las 521 clases sobre todo el audio dado."""
        if not self.available:
            return None
        x = resample(samples, samplerate)
        if len(x) < WINDOW:
            x = np.pad(x, (0, WINDOW - len(x)))
        # el modelo espera audio a escala "normal"; normalizar el volumen
        # evita que una música baja parezca silencio
        peak = float(np.max(np.abs(x))) if len(x) else 0.0
        if peak > 1e-4:
            x = x * min(0.5 / peak, 50.0)
        starts = range(0, len(x) - WINDOW + 1, hop)
        out = []
        with self._lock:
            for s in starts:
                self._it.set_tensor(self._in, x[s:s + WINDOW])
                self._it.invoke()
                out.append(np.array(self._it.get_tensor(self._out)).reshape(-1))
        return np.mean(out, axis=0)

    def music_score(self, samples: np.ndarray, samplerate: int) -> float | None:
        sc = self.scores(samples, samplerate)
        if sc is None:
            return None
        return float(np.max(sc[MUSIC]))


    def _analyze(self, samples: np.ndarray, samplerate: int) -> tuple[float, str] | None:
        sc = self.scores(samples, samplerate, hop=WINDOW)
        if sc is None:
            return None
        i = int(np.argmax(sc))
        top = self.labels[i] if i < len(self.labels) else str(i)
        return float(np.max(sc[MUSIC])), top

    async def analyze(self, samples: np.ndarray, samplerate: int) -> tuple[float, str] | None:
        """(puntaje de música 0..1, clase más probable), en otro hilo para no
        frenar la app."""
        if not self.available:
            return None
        return await asyncio.to_thread(self._analyze, samples, samplerate)


SPEECH_LABELS = {
    "Speech", "Child speech", "Conversation", "Narration", "Babbling", "Shout",
    "Yell", "Whispering", "Laughter", "Giggle", "Chuckle", "Crying",
}
TV_LABELS = {"Television", "Radio"}
BACKGROUND_LABELS = {
    "Silence", "White noise", "Pink noise", "Static", "Noise", "Hum",
    "Mains hum", "Environmental noise", "Inside, small room",
    "Inside, large room or hall", "Field recording", "Air conditioning",
    "Mechanical fan", "Throbbing", "Vibration",
}


def describe(score: float, top: str, threshold: float) -> str:
    """Qué se oye, en castellano, para la pantalla."""
    if score >= threshold:
        return "música"
    if top in SPEECH_LABELS:
        return "voces"
    if top in TV_LABELS:
        return "tele / radio"
    if top in BACKGROUND_LABELS:
        return "ruido de fondo"
    return f"ruido ({top})"


def load_labels(path: str | Path) -> list[str]:
    return [l.strip() for l in Path(path).read_text().splitlines() if l.strip()]
