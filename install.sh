#!/bin/bash
# HomeBoard installer for Raspberry Pi OS (desktop). Run from the homeboard folder:  ./install.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
USER_NAME="$(whoami)"

echo "==> Installing packages"
sudo apt-get update -qq
sudo apt-get install -y python3 python3-dateutil fonts-noto-color-emoji fonts-ipafont-gothic curl unclutter
command -v chromium-browser >/dev/null || command -v chromium >/dev/null || sudo apt-get install -y chromium-browser || sudo apt-get install -y chromium

[ -f "$DIR/config.json" ] || { cp "$DIR/config.example.json" "$DIR/config.json"; echo "==> Created config.json (edit it to add your calendars)"; }
chmod +x "$DIR/kiosk.sh" "$DIR/server.py"

echo "==> Installing server as a service"
sudo tee /etc/systemd/system/homeboard.service >/dev/null <<UNIT
[Unit]
Description=HomeBoard dashboard server
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=/usr/bin/python3 $DIR/server.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now homeboard

echo "==> Setting kiosk to start at login"
mkdir -p ~/.config/autostart ~/.config/labwc
cat > ~/.config/autostart/homeboard.desktop <<DESK
[Desktop Entry]
Type=Application
Name=HomeBoard
Exec=$DIR/kiosk.sh
DESK
# a user labwc autostart replaces the system one, so start from a copy of it (keeps the panel/desktop)
[ -f ~/.config/labwc/autostart ] || cp /etc/xdg/labwc/autostart ~/.config/labwc/autostart 2>/dev/null || true
grep -q homeboard ~/.config/labwc/autostart 2>/dev/null || echo "$DIR/kiosk.sh &" >> ~/.config/labwc/autostart

echo "==> Turning off screen blanking"
sudo raspi-config nonint do_blanking 1 2>/dev/null || true

IP=$(hostname -I | awk '{print $1}')
echo
echo "Done! Dashboard: http://$IP:8080 (view it from any device on your network)"
echo "Edit $DIR/config.json then reboot (or: sudo systemctl restart homeboard)"
