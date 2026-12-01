"""Demo en tiempo real de LaurenGurgiolo/vit-micro-facial-expressions.

La webcam del navegador manda frames al servidor (Gradio streaming); en cada
frame detectamos rostros con OpenCV, clasificamos cada rostro con el ViT y
devolvemos el frame anotado más las probabilidades del rostro principal.
"""

import time

import cv2
import gradio as gr
import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForImageClassification

MODEL_ID = "LaurenGurgiolo/vit-micro-facial-expressions"

# El config.json del modelo trae etiquetas genéricas (LABEL_0..LABEL_8).
# El dataset (imagefolder) usa "happy"/"sad" en train y "happiness"/"sadness"
# en test, por eso hay 9 salidas en orden alfabético de carpeta:
#   0 anger, 1 disgust, 2 fear, 3 happiness, 4 happy, 5 neutral,
#   6 sad, 7 sadness, 8 surprise
# (verificado clasificando imágenes del split de test). Sumamos las
# probabilidades de las salidas duplicadas para quedarnos con 7 emociones.
LABELS = ["enojo", "asco", "miedo", "felicidad", "neutral", "tristeza", "sorpresa"]
OUTPUT_TO_LABEL = [0, 1, 2, 3, 3, 4, 5, 5, 6]  # índice de salida -> índice en LABELS
COLORS = {  # RGB
    "enojo": (230, 57, 70),
    "asco": (106, 153, 78),
    "miedo": (155, 93, 229),
    "felicidad": (255, 190, 11),
    "neutral": (173, 181, 189),
    "tristeza": (58, 134, 255),
    "sorpresa": (255, 0, 110),
}

device = "cuda" if torch.cuda.is_available() else "cpu"
processor = AutoImageProcessor.from_pretrained(MODEL_ID)
model = AutoModelForImageClassification.from_pretrained(MODEL_ID).to(device).eval()
torch.set_num_threads(max(1, torch.get_num_threads()))

face_detector = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)


def detect_faces(rgb: np.ndarray, max_faces: int):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    faces = face_detector.detectMultiScale(
        gray, scaleFactor=1.15, minNeighbors=6, minSize=(60, 60)
    )
    # Los más grandes primero (más cercanos a la cámara).
    faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
    return faces[:max_faces]


def crop_face(rgb: np.ndarray, box, margin: float = 0.2) -> Image.Image:
    x, y, w, h = box
    H, W = rgb.shape[:2]
    mx, my = int(w * margin), int(h * margin)
    x0, y0 = max(0, x - mx), max(0, y - my)
    x1, y1 = min(W, x + w + mx), min(H, y + h + my)
    face = rgb[y0:y1, x0:x1]
    # Gran parte del entrenamiento (FER-2013) es en escala de grises:
    # convertir el recorte a gris y volver a 3 canales suele ayudar.
    face = cv2.cvtColor(cv2.cvtColor(face, cv2.COLOR_RGB2GRAY), cv2.COLOR_GRAY2RGB)
    return Image.fromarray(face)


@torch.inference_mode()
def classify(faces: list[Image.Image]) -> np.ndarray:
    inputs = processor(images=faces, return_tensors="pt").to(device)
    probs9 = torch.softmax(model(**inputs).logits, dim=-1).cpu().numpy()
    probs = np.zeros((probs9.shape[0], len(LABELS)), dtype=np.float32)
    for out_idx, lbl_idx in enumerate(OUTPUT_TO_LABEL[: probs9.shape[1]]):
        probs[:, lbl_idx] += probs9[:, out_idx]
    return probs


def draw(rgb: np.ndarray, box, label: str, score: float):
    x, y, w, h = box
    color = COLORS[label]
    thick = max(2, rgb.shape[1] // 320)
    cv2.rectangle(rgb, (x, y), (x + w, y + h), color, thick)
    text = f"{label} {score:.0%}"
    scale = max(0.6, rgb.shape[1] / 900)
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
    ty = max(th + 8, y)
    cv2.rectangle(rgb, (x, ty - th - 8), (x + tw + 8, ty), color, -1)
    cv2.putText(rgb, text, (x + 4, ty - 5), cv2.FONT_HERSHEY_SIMPLEX, scale,
                (0, 0, 0), 2, cv2.LINE_AA)


def process(frame, max_faces, state):
    if frame is None:
        return None, None, "Esperando cámara…", state

    t0 = time.perf_counter()
    rgb = np.ascontiguousarray(frame)
    boxes = detect_faces(rgb, int(max_faces))

    if len(boxes) == 0:
        return rgb, None, "No se detectó ningún rostro", state

    probs = classify([crop_face(rgb, b) for b in boxes])

    # Suavizado exponencial del rostro principal para que no "parpadee".
    main = probs[0]
    prev = state.get("ema")
    ema = main if prev is None else 0.6 * prev + 0.4 * main
    state["ema"] = ema

    annotated = rgb.copy()
    for box, p in zip(boxes, probs):
        i = int(p.argmax())
        draw(annotated, box, LABELS[i], float(p[i]))

    dt = (time.perf_counter() - t0) * 1000
    info = f"{len(boxes)} rostro(s) · {dt:.0f} ms por frame · {device.upper()}"
    return annotated, {LABELS[i]: float(ema[i]) for i in range(len(LABELS))}, info, state


def process_image(image, max_faces):
    """Versión no-streaming para fotos subidas."""
    out, probs, info, _ = process(image, max_faces, {})
    return out, probs, info


with gr.Blocks(title="Micro-expresiones faciales en tiempo real") as demo:
    gr.Markdown(
        "# 😐 Micro-expresiones faciales en tiempo real\n"
        f"Modelo: [`{MODEL_ID}`](https://huggingface.co/{MODEL_ID}) (ViT). "
        "Activá la cámara, el video se analiza frame a frame: se detecta cada "
        "rostro y se clasifica en 7 emociones."
    )
    with gr.Tabs():
        with gr.Tab("🎥 Webcam en vivo"):
            state = gr.State({})
            with gr.Row():
                with gr.Column():
                    cam = gr.Image(sources=["webcam"], streaming=True,
                                   type="numpy", label="Cámara")
                    max_faces = gr.Slider(1, 5, value=1, step=1,
                                          label="Máx. rostros a analizar")
                with gr.Column():
                    out_img = gr.Image(label="Resultado", type="numpy")
                    out_lbl = gr.Label(num_top_classes=7, label="Emoción (rostro principal)")
                    out_info = gr.Markdown()
            cam.stream(
                process,
                inputs=[cam, max_faces, state],
                outputs=[out_img, out_lbl, out_info, state],
                stream_every=0.25,  # ~4 fps enviados; con GPU se puede bajar
                time_limit=120,
                concurrency_limit=4,
            )
        with gr.Tab("🖼️ Imagen"):
            with gr.Row():
                with gr.Column():
                    img_in = gr.Image(sources=["upload", "webcam", "clipboard"],
                                      type="numpy", label="Imagen")
                    img_faces = gr.Slider(1, 5, value=3, step=1, label="Máx. rostros")
                    btn = gr.Button("Analizar", variant="primary")
                with gr.Column():
                    img_out = gr.Image(label="Resultado", type="numpy")
                    img_lbl = gr.Label(num_top_classes=7, label="Emoción (rostro principal)")
                    img_info = gr.Markdown()
            btn.click(process_image, [img_in, img_faces], [img_out, img_lbl, img_info])

    gr.Markdown(
        "⚠️ *Demo con fines de prueba. El reconocimiento de emociones es "
        "subjetivo y el modelo puede fallar con poca luz, poses extremas o "
        "rostros tapados. Los frames no se guardan.*"
    )

if __name__ == "__main__":
    demo.queue().launch()
