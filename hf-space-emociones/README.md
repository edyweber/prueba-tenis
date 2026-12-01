---
title: Micro-expresiones faciales en tiempo real
emoji: 😐
colorFrom: indigo
colorTo: pink
sdk: gradio
app_file: app.py
pinned: false
license: afl-3.0
models:
  - LaurenGurgiolo/vit-micro-facial-expressions
short_description: Reconocimiento de emociones con webcam en vivo (ViT)
---

# Micro-expresiones faciales en tiempo real

Demo de [`LaurenGurgiolo/vit-micro-facial-expressions`](https://huggingface.co/LaurenGurgiolo/vit-micro-facial-expressions)
con la webcam del navegador.

- Detección de rostros con OpenCV (Haar cascade).
- Cada rostro se recorta, se pasa a escala de grises (el entrenamiento es mayormente FER-2013) y se clasifica con el ViT.
- Probabilidades del rostro principal suavizadas entre frames.
- Pestaña extra para analizar una imagen suelta.

Etiquetas: el `config.json` del modelo solo trae `LABEL_0..LABEL_8`. Las 9 salidas
corresponden al orden alfabético de las carpetas del dataset, que mezcla nombres entre
train y test: `anger, disgust, fear, happiness, happy, neutral, sad, sadness, surprise`
(verificado clasificando imágenes del split de test). La app suma `happiness+happy` y
`sad+sadness` para mostrar 7 emociones.
