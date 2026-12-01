---
title: Micro-expresiones en vivo
emoji: 😐
colorFrom: indigo
colorTo: pink
sdk: static
pinned: false
license: afl-3.0
short_description: Emociones faciales con la webcam, 100% en el navegador
models:
  - LaurenGurgiolo/vit-micro-facial-expressions
  - pirisman-weber/vit-micro-facial-expressions-onnx
custom_headers:
  cross-origin-embedder-policy: require-corp
  cross-origin-opener-policy: same-origin
  cross-origin-resource-policy: cross-origin
---

# Micro-expresiones faciales en tiempo real (Space estático)

Demo de [`LaurenGurgiolo/vit-micro-facial-expressions`](https://huggingface.co/LaurenGurgiolo/vit-micro-facial-expressions)
que corre **entera en el navegador**: el video de la webcam no sale del dispositivo.

- **Detección de rostros:** MediaPipe BlazeFace (WASM), en el hilo principal.
- **Clasificación:** el ViT convertido a ONNX ([`pirisman-weber/vit-micro-facial-expressions-onnx`](https://huggingface.co/pirisman-weber/vit-micro-facial-expressions-onnx))
  con transformers.js, dentro de un Web Worker para que el video no se trabe.
- Cada rostro se recorta con margen, se pasa a escala de grises (el entrenamiento es mayormente FER-2013) y
  las probabilidades del rostro principal se suavizan entre frames.
- Precisión elegible: int8 (87 MB, por defecto) o fp32 (343 MB). El modelo queda en la caché del navegador.

## Archivos

| Archivo | Qué es |
|---|---|
| `index.html`, `style.css`, `app.js` | Interfaz, cámara, detección de rostros y dibujo |
| `worker.js` | Clasificación con transformers.js |
| `vendor/` | transformers.js 3.8.1, ONNX Runtime Web y MediaPipe Tasks Vision (se genera con `fetch_vendor.sh`) |
| `export_onnx.py` | Script usado para convertir y cuantizar el modelo |

## Probar localmente

```bash
./fetch_vendor.sh
python3 -m http.server 8000
```

Y abrí http://localhost:8000 (la cámara requiere `localhost` o HTTPS).
