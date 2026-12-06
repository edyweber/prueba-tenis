#!/usr/bin/env bash
# Abre la pantalla a pantalla completa. Se llama desde el autostart del escritorio.
set -u
URL="${1:-http://localhost:8080}"
# Esperar a que el servicio responda.
for _ in $(seq 1 60); do
  curl -fs "$URL/api/state" >/dev/null && break
  sleep 1
done
BROWSER=$(command -v chromium || command -v chromium-browser)
exec "$BROWSER" --kiosk --noerrdialogs --disable-infobars --no-first-run \
  --disable-session-crashed-bubble --check-for-update-interval=31536000 \
  --password-store=basic --autoplay-policy=no-user-gesture-required "$URL"
