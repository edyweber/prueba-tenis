// Worker de clasificación: corre el ViT (ONNX) fuera del hilo principal para
// que el video y la detección de rostros sigan fluidos.
import {
  AutoProcessor,
  AutoModelForImageClassification,
  RawImage,
  env,
} from './vendor/transformers.min.js';

const MODEL_ID = 'pirisman-weber/vit-micro-facial-expressions-onnx';

// Las 9 salidas del modelo (orden alfabético de las carpetas del dataset, que
// mezcla "happy/sad" de train con "happiness/sadness" de test) se agrupan en 7.
const GROUPS = {
  anger: 'enojo', disgust: 'asco', fear: 'miedo',
  happiness: 'felicidad', happy: 'felicidad', neutral: 'neutral',
  sad: 'tristeza', sadness: 'tristeza', surprise: 'sorpresa',
};
const LABELS = ['enojo', 'asco', 'miedo', 'felicidad', 'neutral', 'tristeza', 'sorpresa'];

env.allowLocalModels = false;
env.backends.onnx.wasm.wasmPaths = new URL('./vendor/', import.meta.url).href;
env.backends.onnx.wasm.numThreads = self.crossOriginIsolated
  ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;

let processor = null;
let model = null;
let id2label = null;

async function load({ dtype, modelHost }) {
  if (modelHost) env.remoteHost = modelHost;
  const files = new Map();
  const progress_callback = (p) => {
    if (p.status !== 'progress' || !p.total) return;
    files.set(p.file, [p.loaded, p.total]);
    let loaded = 0, total = 0;
    for (const [l, t] of files.values()) { loaded += l; total += t; }
    self.postMessage({ type: 'progress', loaded, total });
  };
  if (model) { await model.dispose?.(); model = null; }
  processor ??= await AutoProcessor.from_pretrained(MODEL_ID);
  model = await AutoModelForImageClassification.from_pretrained(MODEL_ID, {
    dtype, device: 'wasm', progress_callback,
  });
  id2label = model.config.id2label;
  self.postMessage({ type: 'ready', dtype, threads: env.backends.onnx.wasm.numThreads });
}

function groupProbs(logits, row, n) {
  let max = -Infinity;
  for (let k = 0; k < n; k++) max = Math.max(max, logits[row * n + k]);
  const exps = [];
  let sum = 0;
  for (let k = 0; k < n; k++) { const e = Math.exp(logits[row * n + k] - max); exps.push(e); sum += e; }
  const out = new Array(LABELS.length).fill(0);
  for (let k = 0; k < n; k++) {
    const idx = LABELS.indexOf(GROUPS[id2label[k]]);
    if (idx >= 0) out[idx] += exps[k] / sum;
  }
  return out;
}

async function classify({ id, crops }) {
  const t0 = performance.now();
  const images = crops.map((c) => new RawImage(c.data, c.width, c.height, 3));
  const inputs = await processor(images);
  const { logits } = await model(inputs);
  const n = logits.dims[1];
  const probs = crops.map((_, r) => groupProbs(logits.data, r, n));
  self.postMessage({ type: 'result', id, probs, ms: performance.now() - t0 });
}

self.onmessage = async ({ data }) => {
  try {
    if (data.type === 'load') await load(data);
    else if (data.type === 'classify') await classify(data);
  } catch (err) {
    self.postMessage({ type: 'error', stage: data.type, message: String(err?.message ?? err) });
  }
};
