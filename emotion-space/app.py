"""
Demo de reconocimiento de emociones en video en tiempo real (webcam).

Modelo objetivo: migdady85/EmotionRecognition (VGG16 fine-tuned, Keras, 224x224, 7 emociones).
Ese repo NO publica los pesos (emotion_model_finetuned224.h5). Por eso:
  1. Si existe `emotion_model_finetuned224.h5` junto a app.py (o en MODEL_REPO vía hf_hub), se usa ese.
  2. Si no, se usa un modelo público con las mismas 7 etiquetas (trpakov/vit-face-expression).
"""
import os
import time

import cv2
import gradio as gr
import numpy as np

LABELS = ["Angry", "Disgust", "Fear", "Happy", "Neutral", "Sad", "Surprise"]
# Peso de cada emoción para el "nivel de positividad" (-1 a 1)
POSITIVITY = {"Angry": -1.0, "Disgust": -0.8, "Fear": -0.8, "Happy": 1.0,
              "Neutral": 0.0, "Sad": -0.7, "Surprise": 0.4}
COLORS = {"Angry": (230, 60, 60), "Disgust": (120, 160, 40), "Fear": (150, 80, 200),
          "Happy": (250, 200, 40), "Neutral": (180, 180, 180), "Sad": (60, 120, 230),
          "Surprise": (250, 130, 30)}  # RGB

H5_NAME = "emotion_model_finetuned224.h5"
MODEL_REPO = os.getenv("MODEL_REPO", "migdady85/EmotionRecognition")
FALLBACK_REPO = os.getenv("FALLBACK_REPO", "trpakov/vit-face-expression")


# ---------------------------------------------------------------- carga del modelo
def _find_h5():
    if os.path.exists(H5_NAME):
        return H5_NAME
    try:
        from huggingface_hub import hf_hub_download
        return hf_hub_download(MODEL_REPO, H5_NAME)
    except Exception:
        return None


def load_predictor():
    h5 = _find_h5()
    if h5:
        from tensorflow.keras.applications.vgg16 import preprocess_input
        from tensorflow.keras.models import load_model
        model = load_model(h5)

        def predict(faces_rgb):  # lista de arrays RGB
            batch = np.stack([cv2.resize(f, (224, 224))[..., ::-1] for f in faces_rgb])  # a BGR como en el README
            probs = model.predict(preprocess_input(batch.astype("float32")), verbose=0)
            return [dict(zip(LABELS, map(float, p))) for p in probs]

        return predict, f"{MODEL_REPO} (VGG16 Keras)"

    import torch
    from PIL import Image
    from transformers import AutoImageProcessor, AutoModelForImageClassification
    torch.set_num_threads(max(1, os.cpu_count() or 1))
    processor = AutoImageProcessor.from_pretrained(FALLBACK_REPO)
    model = AutoModelForImageClassification.from_pretrained(FALLBACK_REPO).eval()
    id2label = {i: l.capitalize() for i, l in model.config.id2label.items()}

    @torch.inference_mode()
    def predict(faces_rgb):
        inputs = processor(images=[Image.fromarray(f) for f in faces_rgb], return_tensors="pt")
        probs = model(**inputs).logits.softmax(-1).numpy()
        return [{id2label[i]: float(p[i]) for i in range(len(p))} for p in probs]

    return predict, f"{FALLBACK_REPO} (fallback: {MODEL_REPO} no publica pesos)"


PREDICT, MODEL_NAME = load_predictor()
FACE_DET = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")


# ---------------------------------------------------------------- procesamiento
def detect_faces(rgb, max_faces=3):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    faces = FACE_DET.detectMultiScale(gray, scaleFactor=1.2, minNeighbors=5, minSize=(60, 60))
    faces = sorted(faces, key=lambda b: b[2] * b[3], reverse=True)[:max_faces]
    out = []
    H, W = gray.shape
    for x, y, w, h in faces:  # margen del 15% para incluir frente/mentón
        m = int(0.15 * w)
        out.append((max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m)))
    return out


def positivity(probs):
    return sum(POSITIVITY.get(k, 0) * v for k, v in probs.items())


def draw(rgb, box, probs):
    x1, y1, x2, y2 = box
    top = max(probs, key=probs.get)
    color = COLORS.get(top, (255, 255, 255))
    cv2.rectangle(rgb, (x1, y1), (x2, y2), color, 3)
    text = f"{top} {probs[top]*100:.0f}%"
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.8, 2)
    cv2.rectangle(rgb, (x1, max(0, y1 - th - 12)), (x1 + tw + 10, y1), color, -1)
    cv2.putText(rgb, text, (x1 + 5, y1 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2, cv2.LINE_AA)


def process(frame, state):
    if frame is None:
        return None, {}, "Sin video", state
    t0 = time.time()
    rgb = np.ascontiguousarray(frame[..., :3])
    boxes = detect_faces(rgb)
    if not boxes:
        return rgb, {}, "😶 No se detecta ninguna cara", state

    results = PREDICT([rgb[y1:y2, x1:x2] for x1, y1, x2, y2 in boxes])
    # suavizado temporal (EMA) para la cara principal, evita parpadeos
    main = results[0]
    if state:
        main = {k: 0.6 * main[k] + 0.4 * state.get(k, main[k]) for k in main}
    results[0] = main
    for box, probs in zip(boxes, results):
        draw(rgb, box, probs)

    pos = positivity(main)
    bar = "🟩" * round((pos + 1) * 5) + "⬜" * (10 - round((pos + 1) * 5))
    info = (f"**Positividad:** {pos:+.2f}  {bar}\n\n"
            f"Caras: {len(boxes)} · {(time.time() - t0) * 1000:.0f} ms/frame")
    return rgb, main, info, main


# ---------------------------------------------------------------- UI
with gr.Blocks(title="Emotion Recognition en vivo") as demo:
    gr.Markdown("# 🎭 Reconocimiento de emociones en tiempo real\n"
                "Permití el acceso a la cámara y presioná **grabar**. "
                f"Modelo: `{MODEL_NAME}`")
    state = gr.State({})
    with gr.Row():
        with gr.Column():
            cam = gr.Image(sources=["webcam"], streaming=True, type="numpy", label="Cámara")
        with gr.Column():
            out_img = gr.Image(label="Resultado", type="numpy")
            info = gr.Markdown()
            label = gr.Label(num_top_classes=7, label="Probabilidades (cara principal)")
    cam.stream(process, [cam, state], [out_img, label, info, state],
               stream_every=0.25, time_limit=300, concurrency_limit=4)

    with gr.Accordion("Probar con una imagen", open=False):
        up = gr.Image(sources=["upload", "clipboard"], type="numpy")
        up_out, up_lbl, up_info = gr.Image(), gr.Label(num_top_classes=7), gr.Markdown()
        up.change(lambda f: process(f, {})[:3], up, [up_out, up_lbl, up_info])

if __name__ == "__main__":
    demo.queue().launch()
