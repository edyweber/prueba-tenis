"""Servidor local para probar modelos de edad/género por voz.

Uso:
    uvicorn app:app --reload
y abrir http://localhost:8000
"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import models

STATIC = Path(__file__).parent / "static"
MAX_SECONDS = 60

app = FastAPI(title="Edad y género por voz")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/models")
def list_models():
    return [
        {
            "id": m.id,
            "task": m.task,
            "description": m.description,
            "size": m.size,
            "loaded": models.is_loaded(m.id),
            "url": f"https://huggingface.co/{m.id}",
        }
        for m in models.MODELS
    ]


def _read_audio(data: bytes) -> np.ndarray:
    """El navegador ya manda WAV mono a 16 kHz; igual normalizamos por si acaso."""
    try:
        audio, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"No se pudo leer el audio: {e}") from e
    audio = audio.mean(axis=1)
    if sr != models.SAMPLE_RATE:
        # Re-muestreo lineal simple (el front ya entrega 16 kHz en el caso normal).
        n = int(len(audio) * models.SAMPLE_RATE / sr)
        audio = np.interp(
            np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio
        ).astype(np.float32)
    if len(audio) < models.SAMPLE_RATE * 0.5:
        raise HTTPException(400, "El audio es demasiado corto (mínimo 0,5 s).")
    return audio[: models.SAMPLE_RATE * MAX_SECONDS]


@app.post("/api/predict")
async def predict(file: UploadFile = File(...), model_id: str = Form(...)):
    audio = _read_audio(await file.read())
    try:
        return await run_in_threadpool(models.predict, model_id, audio)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"{type(e).__name__}: {e}") from e


app.mount("/static", StaticFiles(directory=STATIC), name="static")
