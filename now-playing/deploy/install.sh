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
# Autostart estandar (XDG): funciona con labwc, wayfire y X11 en Raspberry Pi OS.
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/now-playing-kiosk.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Now Playing
Exec=$APP/deploy/kiosk.sh
X-GNOME-Autostart-enabled=true
DESKTOP
# Versiones anteriores de este instalador escribian ~/.config/labwc/autostart,
# que puede reemplazar el autostart del escritorio: sacar esa linea.
if [ -f "$HOME/.config/labwc/autostart" ]; then
  sed -i '\#now-playing/deploy/kiosk.sh#d' "$HOME/.config/labwc/autostart"
  [ -s "$HOME/.config/labwc/autostart" ] || rm -f "$HOME/.config/labwc/autostart"
fi
if [ -f "$HOME/.config/wayfire.ini" ]; then
  sed -i '\#^nowplaying = .*kiosk.sh#d' "$HOME/.config/wayfire.ini"
fi

echo
echo "Listo. Proximos pasos:"
echo "  cd $APP"
echo "  1) .venv/bin/python -m nowplaying devices                   # elegir microfono"
echo "  2) .venv/bin/python -m nowplaying -c config.toml levels     # calibrar silence_db"
echo "  3) nano config.toml"
echo "     systemctl --user restart now-playing"
echo "  Logs: sudo journalctl _SYSTEMD_USER_UNIT=now-playing.service -f"
