---
title: Emotion Recognition Live
emoji: 🎭
colorFrom: indigo
colorTo: pink
sdk: static
app_file: index.html
pinned: false
license: apache-2.0
---

# Reconocimiento de emociones en tiempo real

Demo con webcam que corre **100% en el navegador** (sin servidor, gratis):

- Detección de caras: MediaPipe BlazeFace (`blaze_face_short_range.tflite`).
- Clasificación de 7 emociones (Angry, Disgust, Fear, Happy, Neutral, Sad, Surprise) con
  [`trpakov/vit-face-expression`](https://huggingface.co/trpakov/vit-face-expression) (Apache-2.0),
  exportado a ONNX y cuantizado a int8 (`model/`), ejecutado con transformers.js.
- Nivel de positividad calculado a partir de las probabilidades.

Se usa este modelo en lugar de [`migdady85/EmotionRecognition`](https://huggingface.co/migdady85/EmotionRecognition)
porque ese repositorio no publica el archivo de pesos (`emotion_model_finetuned224.h5`).
