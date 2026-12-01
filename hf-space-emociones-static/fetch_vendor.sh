#!/usr/bin/env bash
# Descarga las librerías JS/WASM que la app sirve localmente (carpeta vendor/).
# Se incluyen dentro del Space para que funcione sin depender de CDNs externos.
set -euo pipefail
cd "$(dirname "$0")"
TRANSFORMERS_VERSION=3.8.1
MEDIAPIPE_VERSION=1.2.3
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
(cd "$tmp" && npm pack --silent "@huggingface/transformers@$TRANSFORMERS_VERSION" "@mediapipe/tasks-vision@$MEDIAPIPE_VERSION" >/dev/null)
mkdir -p vendor/mediapipe
tar xzf "$tmp/huggingface-transformers-$TRANSFORMERS_VERSION.tgz" -C "$tmp"
cp "$tmp/package/dist/transformers.min.js" \
   "$tmp/package/dist/ort-wasm-simd-threaded.jsep.mjs" \
   "$tmp/package/dist/ort-wasm-simd-threaded.jsep.wasm" vendor/
rm -rf "$tmp/package"
tar xzf "$tmp/mediapipe-tasks-vision-$MEDIAPIPE_VERSION.tgz" -C "$tmp"
cp "$tmp/package/vision_bundle.mjs" vendor/mediapipe/
cp "$tmp/package/wasm/vision_wasm_internal.js" "$tmp/package/wasm/vision_wasm_internal.wasm" vendor/mediapipe/
curl -sSfL -o vendor/mediapipe/blaze_face_short_range.tflite \
  https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite
echo "vendor/ listo:"; find vendor -type f | sort
