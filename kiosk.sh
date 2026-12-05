#!/bin/bash
# Opens the dashboard full-screen. Started automatically at desktop login.
exec 9>/tmp/homeboard-kiosk.lock
flock -n 9 || exit 0          # already running

# wait for the local server
for i in $(seq 1 60); do curl -s -o /dev/null http://localhost:8080 && break; sleep 2; done

xset s off -dpms s noblank 2>/dev/null   # no screensaver (X11)
BROWSER=$(command -v chromium-browser || command -v chromium)
exec "$BROWSER" --kiosk --noerrdialogs --disable-infobars --no-first-run \
  --disable-session-crashed-bubble --disable-features=Translate --check-for-update-interval=31536000 \
  --password-store=basic --incognito http://localhost:8080
