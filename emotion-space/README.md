---
title: Emotion Recognition Live
emoji: 🎭
colorFrom: indigo
colorTo: pink
sdk: gradio
sdk_version: 5.50.0
app_file: app.py
pinned: false
license: apache-2.0
---

# Reconocimiento de emociones en tiempo real

Demo con webcam: detecta caras (OpenCV Haar cascade), clasifica 7 emociones
(Angry, Disgust, Fear, Happy, Neutral, Sad, Surprise) y calcula un nivel de positividad.

**Modelo:** pensado para [`migdady85/EmotionRecognition`](https://huggingface.co/migdady85/EmotionRecognition)
(VGG16, 224×224). Ese repo **no incluye el archivo de pesos** `emotion_model_finetuned224.h5`,
así que mientras no esté disponible la app usa
[`trpakov/vit-face-expression`](https://huggingface.co/trpakov/vit-face-expression), que tiene las mismas 7 etiquetas.

Para usar el modelo original: subí `emotion_model_finetuned224.h5` a este Space
y descomentá `tensorflow-cpu` en `requirements.txt`.
