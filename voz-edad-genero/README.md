# Edad y género por voz

Página web local para probar y comparar modelos de Hugging Face que estiman
**edad** y **género** a partir de un audio de voz.

## Instalación

Requiere Python 3.10 o superior.

```bash
cd voz-edad-genero
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Uso

```bash
uvicorn app:app --reload
```

Abrí http://localhost:8000, subí un audio (wav, mp3, m4a, ogg… lo que el navegador
pueda decodificar) o grabá con el micrófono, elegí modelos y apretá **Analizar**.

La primera vez que usás cada modelo se descarga de Hugging Face (entre 0,4 y 1,3 GB)
y queda en la caché (`~/.cache/huggingface`). Las siguientes veces es rápido.

## Modelos incluidos

| Modelo | Qué estima |
|---|---|
| `audeering/wav2vec2-large-robust-6-ft-age-gender` | edad (años) + mujer/hombre/niño |
| `audeering/wav2vec2-large-robust-24-ft-age-gender` | edad (años) + mujer/hombre/niño |
| `alefiury/wav2vec2-large-xlsr-53-gender-recognition-librispeech` | female/male |
| `prithivMLmods/Common-Voice-Gender-Detection` | female/male |

Desde la página también se puede agregar cualquier otro modelo de HF compatible con
el pipeline `audio-classification`. Para dejarlo fijo, sumalo a `MODELS` en `models.py`.

## Cómo funciona

- El navegador decodifica el audio y lo convierte a WAV mono de 16 kHz (no hace falta ffmpeg).
- `app.py` (FastAPI) recibe el WAV y corre el modelo elegido; se analizan como máximo 60 s.
- `models.py` carga cada modelo una sola vez y lo guarda en memoria.
  Los modelos de audEERING tienen dos cabezas (edad y género), así que se cargan con una
  clase propia copiada de su model card; el resto usa `pipeline("audio-classification")`.

## Versión publicada (sin instalar nada)

https://huggingface.co/spaces/pirisman-weber/edad-genero-voz

Es `web/index.html`: una página estática que corre los modelos en el navegador con
onnxruntime-web (versiones ONNX int8). Los modelos de audEERING se convirtieron a ONNX y están en
`pirisman-weber/wav2vec2-large-robust-{6,24}-ft-age-gender-onnx`.
Para actualizarla, subí `web/index.html` como `index.html` al Space.
