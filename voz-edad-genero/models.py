"""Registro de modelos de Hugging Face para estimar edad y género a partir de la voz.

Hay dos tipos de modelos:
  * "audeering": modelos wav2vec2 de audEERING con dos cabezas (edad + género).
    No se pueden usar con `pipeline()`, por eso se define la clase a mano
    (copiada de la model card oficial).
  * "pipeline": cualquier modelo compatible con el pipeline "audio-classification"
    de transformers (devuelve etiquetas con probabilidades).

Para agregar un modelo nuevo alcanza con sumarlo a MODELS.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import numpy as np
import torch
from torch import nn
from transformers import (
    Wav2Vec2Model,
    Wav2Vec2PreTrainedModel,
    Wav2Vec2Processor,
    pipeline,
)

SAMPLE_RATE = 16_000
DEVICE = 0 if torch.cuda.is_available() else -1


# --------------------------------------------------------------------------- #
# Modelo audEERING (edad + género)
# --------------------------------------------------------------------------- #
class ModelHead(nn.Module):
    def __init__(self, config, num_labels):
        super().__init__()
        self.dense = nn.Linear(config.hidden_size, config.hidden_size)
        self.dropout = nn.Dropout(config.final_dropout)
        self.out_proj = nn.Linear(config.hidden_size, num_labels)

    def forward(self, features):
        x = self.dropout(features)
        x = torch.tanh(self.dense(x))
        x = self.dropout(x)
        return self.out_proj(x)


class AgeGenderModel(Wav2Vec2PreTrainedModel):
    def __init__(self, config):
        super().__init__(config)
        self.config = config
        self.wav2vec2 = Wav2Vec2Model(config)
        self.age = ModelHead(config, 1)
        self.gender = ModelHead(config, 3)
        self.post_init()

    def forward(self, input_values):
        hidden_states = self.wav2vec2(input_values)[0]
        hidden_states = torch.mean(hidden_states, dim=1)
        logits_age = self.age(hidden_states)
        logits_gender = torch.softmax(self.gender(hidden_states), dim=1)
        return hidden_states, logits_age, logits_gender


AUDEERING_GENDER_LABELS = ["female", "male", "child"]


# --------------------------------------------------------------------------- #
# Registro
# --------------------------------------------------------------------------- #
@dataclass
class ModelSpec:
    id: str  # id en Hugging Face
    kind: str  # "audeering" | "pipeline"
    task: str  # "edad+género" | "género" | "edad"
    description: str
    size: str = ""


MODELS: list[ModelSpec] = [
    ModelSpec(
        id="audeering/wav2vec2-large-robust-6-ft-age-gender",
        kind="audeering",
        task="edad+género",
        description="audEERING, wav2vec2 recortado a 6 capas. Edad en años + mujer/hombre/niño. Más rápido.",
        size="~0.7 GB",
    ),
    ModelSpec(
        id="audeering/wav2vec2-large-robust-24-ft-age-gender",
        kind="audeering",
        task="edad+género",
        description="audEERING, wav2vec2 de 24 capas. Edad en años + mujer/hombre/niño. Más preciso.",
        size="~1.3 GB",
    ),
    ModelSpec(
        id="alefiury/wav2vec2-large-xlsr-53-gender-recognition-librispeech",
        kind="pipeline",
        task="género",
        description="wav2vec2 XLSR-53 entrenado en LibriSpeech. Clasifica female/male.",
        size="~1.3 GB",
    ),
    ModelSpec(
        id="prithivMLmods/Common-Voice-Gender-Detection",
        kind="pipeline",
        task="género",
        description="wav2vec2 entrenado en Common Voice. Clasifica female/male.",
        size="~0.4 GB",
    ),
]

SPECS = {m.id: m for m in MODELS}


@dataclass
class _Loaded:
    obj: object
    processor: object = None
    lock: threading.Lock = field(default_factory=threading.Lock)


_cache: dict[str, _Loaded] = {}
_cache_lock = threading.Lock()


def get_spec(model_id: str) -> ModelSpec:
    """Devuelve la spec; si el id no está registrado, asume un modelo de pipeline."""
    return SPECS.get(model_id) or ModelSpec(
        id=model_id, kind="pipeline", task="?", description="Modelo personalizado"
    )


def _load(spec: ModelSpec) -> _Loaded:
    with _cache_lock:
        if spec.id in _cache:
            return _cache[spec.id]
        if spec.kind == "audeering":
            processor = Wav2Vec2Processor.from_pretrained(spec.id)
            model = AgeGenderModel.from_pretrained(spec.id).eval()
            if DEVICE >= 0:
                model = model.to("cuda")
            loaded = _Loaded(obj=model, processor=processor)
        else:
            clf = pipeline("audio-classification", model=spec.id, device=DEVICE)
            loaded = _Loaded(obj=clf)
        _cache[spec.id] = loaded
        return loaded


def is_loaded(model_id: str) -> bool:
    return model_id in _cache


def predict(model_id: str, audio: np.ndarray) -> dict:
    """Corre un modelo sobre audio mono float32 a 16 kHz."""
    spec = get_spec(model_id)
    t0 = time.perf_counter()
    loaded = _load(spec)
    load_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    with loaded.lock, torch.inference_mode():
        if spec.kind == "audeering":
            result = _predict_audeering(loaded, audio)
        else:
            result = _predict_pipeline(loaded, audio)
    result.update(
        model=spec.id,
        task=spec.task,
        load_seconds=round(load_s, 2),
        inference_seconds=round(time.perf_counter() - t1, 2),
    )
    return result


def _predict_audeering(loaded: _Loaded, audio: np.ndarray) -> dict:
    inputs = loaded.processor(audio, sampling_rate=SAMPLE_RATE)
    x = torch.from_numpy(np.asarray(inputs["input_values"][0], dtype=np.float32))[None]
    x = x.to(loaded.obj.device)
    _, age, gender = loaded.obj(x)
    age_years = float(age[0, 0].clamp(0, 1)) * 100
    probs = gender[0].cpu().tolist()
    labels = sorted(
        ({"label": l, "score": p} for l, p in zip(AUDEERING_GENDER_LABELS, probs)),
        key=lambda d: -d["score"],
    )
    return {"age": round(age_years, 1), "labels": labels}


def _predict_pipeline(loaded: _Loaded, audio: np.ndarray) -> dict:
    out = loaded.obj({"raw": audio, "sampling_rate": SAMPLE_RATE}, top_k=None)
    labels = [{"label": str(o["label"]), "score": float(o["score"])} for o in out]
    labels.sort(key=lambda d: -d["score"])
    return {"age": None, "labels": labels}
