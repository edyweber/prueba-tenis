#!/usr/bin/env bash
# Instalación en Raspberry Pi OS (Bookworm / Trixie, con escritorio).
# Uso: copiá la carpeta now-playing a ~/now-playing y ejecutá:
#   bash ~/now-playing/deploy/install.sh
set -euo pipefail
APP="$HOME/now-playing"
cd "$APP"

echo "==> Paquetes del sistema"
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev libportaudio2 curl
command -v chromium >/dev/null || command -v chromium-browser >/dev/null || sudo apt-get install -y chromium

echo "==> Entorno de Python"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

[ -f config.toml ] || cp config.example.toml config.toml

echo "==> Servicio"
mkdir -p "$HOME/.config/systemd/user"
cp deploy/now-playing.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now now-playing.service
sudo loginctl enable-linger "$USER"

echo "==> Pantalla en modo kiosco al iniciar el escritorio"
# labwc (Bookworm reciente / Trixie)
mkdir -p "$HOME/.config/labwc"
touch "$HOME/.config/labwc/autostart"
grep -q kiosk.sh "$HOME/.config/labwc/autostart" || echo "$APP/deploy/kiosk.sh &" >> "$HOME/.config/labwc/autostart"
# wayfire (Bookworm original)
if [ -f "$HOME/.config/wayfire.ini" ] && ! grep -q kiosk.sh "$HOME/.config/wayfire.ini"; then
  printf '\n[autostart]\nnowplaying = %s/deploy/kiosk.sh\n' "$APP" >> "$HOME/.config/wayfire.ini"
fi

echo
echo "Listo. Proximos pasos (se pueden correr desde cualquier carpeta):"
echo "  1) $APP/.venv/bin/python -m nowplaying devices    # elegir microfono"
echo "  2) $APP/.venv/bin/python -m nowplaying -c $APP/config.toml levels   # calibrar silence_db"
echo "  3) nano $APP/config.toml"
echo "     systemctl --user restart now-playing"
echo "  Logs: journalctl --user -u now-playing -f"
