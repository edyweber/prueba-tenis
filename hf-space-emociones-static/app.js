// Reconocimiento de micro-expresiones en el navegador.
//  - Detección de rostros: MediaPipe BlazeFace (WASM), en el hilo principal.
//  - Clasificación: ViT de LaurenGurgiolo/vit-micro-facial-expressions en ONNX,
//    con transformers.js dentro de un Web Worker (worker.js).
import { FilesetResolver, FaceDetector } from './vendor/mediapipe/vision_bundle.mjs';

const LABELS = ['enojo', 'asco', 'miedo', 'felicidad', 'neutral', 'tristeza', 'sorpresa'];
const COLORS = {
  enojo: '#e63946',
  asco: '#6a994e',
  miedo: '#9b5de5',
  felicidad: '#f4a908',
  neutral: '#8d939b',
  tristeza: '#3a86ff',
  sorpresa: '#ff006e',
};
const CROP = 224;
const MARGIN = 0.2;
const EMA = 0.4; // peso del frame nuevo en el suavizado

const $ = (id) => document.getElementById(id);
const video = $('video');
const overlay = $('overlay');
const octx = overlay.getContext('2d');
const stage = $('stage');
const toggleBtn = $('toggle');
const statusEl = $('status');
const progressWrap = $('progressWrap');
const progressEl = $('progress');

const cropCanvas = document.createElement('canvas');
cropCanvas.width = cropCanvas.height = CROP;
const cctx = cropCanvas.getContext('2d', { willReadFrequently: true });

// Para pruebas locales: ?modelHost=http://localhost:8001/ descarga el modelo de otro host.
const modelHost = new URLSearchParams(location.search).get('modelHost');
const worker = new Worker(new URL('./worker.js', import.meta.url), { type: 'module' });

let detector = null;
let modelReady = false;
let loadedDtype = null;
let threads = 1;
let pendingBoxes = null;
let loadResolve = null, loadReject = null;
let stream = null;
let running = false;
let busy = false;
let lastResults = []; // [{cx, cy, probs}]
let smoothed = null;
let fpsDet = 0;
let msCls = 0;

// ---------- UI ----------
function setStatus(text) { statusEl.textContent = text; }

function buildBars() {
  $('bars').innerHTML = LABELS.map((l) => `
    <li><span>${l}</span>
      <div class="track"><div class="fill" id="bar-${l}" style="background:${COLORS[l]}"></div></div>
      <span class="pct" id="pct-${l}">0%</span></li>`).join('');
}

function renderBars(probs) {
  if (!probs) {
    $('top').textContent = '—';
    for (const l of LABELS) { $(`bar-${l}`).style.width = '0%'; $(`pct-${l}`).textContent = '0%'; }
    return;
  }
  let best = 0;
  LABELS.forEach((l, i) => {
    const pct = Math.round(probs[i] * 100);
    $(`bar-${l}`).style.width = `${pct}%`;
    $(`pct-${l}`).textContent = `${pct}%`;
    if (probs[i] > probs[best]) best = i;
  });
  $('top').textContent = LABELS[best];
  $('top').style.color = COLORS[LABELS[best]];
}

// ---------- Carga de modelos ----------
async function loadDetector() {
  const fileset = await FilesetResolver.forVisionTasks(new URL('./vendor/mediapipe', import.meta.url).href);
  detector = await FaceDetector.createFromOptions(fileset, {
    baseOptions: {
      modelAssetPath: new URL('./vendor/mediapipe/blaze_face_short_range.tflite', import.meta.url).href,
      delegate: 'CPU',
    },
    runningMode: 'VIDEO',
    minDetectionConfidence: 0.5,
  });
}

function loadClassifier(dtype) {
  if (loadedDtype === dtype && modelReady) return Promise.resolve();
  toggleBtn.disabled = true;
  modelReady = false;
  progressWrap.hidden = false;
  progressEl.style.width = '0%';
  setStatus(`Descargando modelo (${dtype})…`);
  return new Promise((resolve, reject) => {
    loadResolve = resolve; loadReject = reject;
    worker.postMessage({ type: 'load', dtype, modelHost });
  });
}

worker.onmessage = ({ data }) => {
  if (data.type === 'progress') {
    progressEl.style.width = `${(100 * data.loaded) / data.total}%`;
    setStatus(`Descargando modelo… ${(data.loaded / 1e6).toFixed(0)} / ${(data.total / 1e6).toFixed(0)} MB`);
  } else if (data.type === 'ready') {
    modelReady = true; loadedDtype = data.dtype; threads = data.threads;
    progressWrap.hidden = true;
    toggleBtn.disabled = false;
    setStatus(running ? 'Analizando…' : 'Modelo listo. Iniciá la cámara.');
    loadResolve?.();
  } else if (data.type === 'result') {
    onResult(data);
  } else if (data.type === 'error') {
    busy = false;
    if (data.stage === 'load') { loadReject?.(new Error(data.message)); }
    else setStatus(`Error al clasificar: ${data.message}`);
  }
};

// ---------- Inferencia ----------
function cropFace(box) {
  const { originX: x, originY: y, width: w, height: h } = box;
  const side = Math.max(w, h) * (1 + 2 * MARGIN);
  const cx = x + w / 2, cy = y + h / 2;
  cctx.drawImage(video, cx - side / 2, cy - side / 2, side, side, 0, 0, CROP, CROP);
  // El modelo se entrenó mayormente con FER-2013 (escala de grises).
  const img = cctx.getImageData(0, 0, CROP, CROP);
  const d = img.data;
  const rgb = new Uint8ClampedArray(CROP * CROP * 3);
  for (let i = 0, j = 0; i < d.length; i += 4, j += 3) {
    const g = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
    rgb[j] = rgb[j + 1] = rgb[j + 2] = g;
  }
  return { data: rgb, width: CROP, height: CROP };
}

let reqId = 0;
function classify(boxes) {
  busy = true;
  pendingBoxes = boxes.map((b) => ({ cx: b.originX + b.width / 2, cy: b.originY + b.height / 2 }));
  const crops = boxes.map(cropFace);
  worker.postMessage({ type: 'classify', id: ++reqId, crops }, crops.map((c) => c.data.buffer));
}

function onResult({ id, probs, ms }) {
  busy = false;
  if (id !== reqId || !running || !pendingBoxes) return;
  lastResults = pendingBoxes.map((c, i) => ({ ...c, probs: probs[i] }));
  const main = probs[0];
  smoothed = smoothed ? smoothed.map((v, i) => (1 - EMA) * v + EMA * main[i]) : main;
  renderBars(smoothed);
  msCls = msCls ? 0.8 * msCls + 0.2 * ms : ms;
}

function nearestResult(box) {
  const cx = box.originX + box.width / 2, cy = box.originY + box.height / 2;
  let best = null, bestD = Infinity;
  for (const r of lastResults) {
    const d = Math.hypot(r.cx - cx, r.cy - cy);
    if (d < bestD) { bestD = d; best = r; }
  }
  return best && bestD < Math.max(box.width, box.height) ? best : null;
}

function draw(boxes) {
  const mirror = $('mirror').checked;
  octx.clearRect(0, 0, overlay.width, overlay.height);
  const lw = Math.max(2, overlay.width / 300);
  const fs = Math.max(14, overlay.width / 40);
  octx.font = `600 ${fs}px system-ui, sans-serif`;
  boxes.forEach((b, i) => {
    const r = i === 0 && smoothed ? { probs: smoothed } : nearestResult(b);
    let label = '…', color = '#ffffff', p = 0;
    if (r) {
      const k = r.probs.indexOf(Math.max(...r.probs));
      label = LABELS[k]; color = COLORS[label]; p = r.probs[k];
    }
    octx.strokeStyle = color;
    octx.lineWidth = lw;
    octx.strokeRect(b.originX, b.originY, b.width, b.height);
    const text = r ? `${label} ${Math.round(p * 100)}%` : label;
    const tw = octx.measureText(text).width + 12;
    const th = fs + 8;
    const ty = Math.max(0, b.originY - th);
    // El canvas se espeja con CSS: contra-espejamos el texto para que se lea bien.
    octx.save();
    if (mirror) {
      octx.translate(b.originX + b.width, 0);
      octx.scale(-1, 1);
      octx.fillStyle = color; octx.fillRect(0, ty, tw, th);
      octx.fillStyle = '#000'; octx.fillText(text, 6, ty + fs);
    } else {
      octx.fillStyle = color; octx.fillRect(b.originX, ty, tw, th);
      octx.fillStyle = '#000'; octx.fillText(text, b.originX + 6, ty + fs);
    }
    octx.restore();
  });
}

let lastTs = -1, frames = 0, fpsT0 = performance.now();
function loop() {
  if (!running) return;
  if (video.readyState >= 2 && video.currentTime !== lastTs) {
    lastTs = video.currentTime;
    if (overlay.width !== video.videoWidth) {
      overlay.width = video.videoWidth;
      overlay.height = video.videoHeight;
    }
    const maxFaces = Number($('maxFaces').value);
    const dets = detector.detectForVideo(video, performance.now()).detections
      .map((d) => d.boundingBox)
      .filter(Boolean)
      .sort((a, b) => b.width * b.height - a.width * a.height)
      .slice(0, maxFaces);
    if (dets.length && !busy && modelReady) classify(dets);
    if (!dets.length) { lastResults = []; smoothed = null; renderBars(null); }
    draw(dets);
    frames++;
    const now = performance.now();
    if (now - fpsT0 > 1000) {
      fpsDet = (frames * 1000) / (now - fpsT0); frames = 0; fpsT0 = now;
      $('perf').textContent = `${dets.length} rostro(s) · video ${fpsDet.toFixed(0)} fps · ` +
        `clasificación ${msCls.toFixed(0)} ms (${loadedDtype}, WASM ${threads} hilo${threads > 1 ? 's' : ''})`;
      if (!dets.length) setStatus('No se detecta ningún rostro');
      else setStatus('Analizando…');
    }
  }
  requestAnimationFrame(loop);
}

// ---------- Cámara ----------
async function start() {
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: 'user' },
      audio: false,
    });
  } catch (err) {
    setStatus(`No se pudo acceder a la cámara: ${err.message ?? err}`);
    return;
  }
  video.srcObject = stream;
  await video.play();
  $('placeholder').hidden = true;
  running = true;
  toggleBtn.textContent = 'Detener';
  setStatus('Analizando…');
  requestAnimationFrame(loop);
}

function stop() {
  running = false;
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
  video.srcObject = null;
  octx.clearRect(0, 0, overlay.width, overlay.height);
  $('placeholder').hidden = false;
  lastResults = []; smoothed = null; busy = false; renderBars(null);
  toggleBtn.textContent = 'Iniciar cámara';
  setStatus('Cámara detenida.');
}

toggleBtn.addEventListener('click', () => (running ? stop() : start()));
$('dtype').addEventListener('change', (e) => loadClassifier(e.target.value).catch(onLoadError));
$('mirror').addEventListener('change', (e) => stage.classList.toggle('mirror', e.target.checked));
stage.classList.toggle('mirror', $('mirror').checked);

function onLoadError(err) {
  console.error(err);
  progressWrap.hidden = true;
  setStatus(`Error cargando modelos: ${err.message ?? err}`);
}

buildBars();
(async () => {
  try {
    setStatus('Cargando detector de rostros…');
    await loadDetector();
    await loadClassifier($('dtype').value);
    toggleBtn.textContent = 'Iniciar cámara';
  } catch (err) {
    onLoadError(err);
  }
})();
