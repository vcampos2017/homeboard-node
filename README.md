# HomeBoard — a DIY DAKboard replacement for Raspberry Pi

Shows your calendars (5-day agenda), a big clock, a countdown, current weather + forecast,
National Weather Service alerts, and rotating news headlines. No subscription, no accounts.

- Weather: Open-Meteo (free, no key). Alerts: api.weather.gov (free, no key).
- Calendars: any iCal/ICS link (Google, Outlook, iCloud, school calendars).
- News: any RSS/Atom feed.

## Install on the Pi (Raspberry Pi OS with desktop)

```bash
cd ~
git clone https://github.com/vcampos2017/homeboard-node.git
cd homeboard-node
./install.sh
nano config.json           # add your calendar links (see below)
sudo reboot
```

After reboot the Pi opens the board full-screen. You can also view it from any
computer on your network at `http://<pi-ip>:8080`.

## Getting your Google Calendar link
Google Calendar (on a computer) → Settings → click the calendar on the left →
**Integrate calendar** → copy **Secret address in iCal format**. Paste it as a `url`
in `config.json`. Repeat for each calendar and give each its own `color`.
(Keep that link private: anyone with it can read the calendar.)

## Updating
```bash
cd ~/homeboard-node && git pull && sudo systemctl restart homeboard
```

## Your secrets stay on the Pi
`config.json` holds your private calendar links and is listed in `.gitignore`, so git never uploads it.
Only `config.example.json` (no secrets) lives in this repo.

## Config tips
- `countdowns`: the nearest upcoming one is shown. `"yearly": true` repeats every year.
- `weather.lat/lon`: set to your neighborhood for more accurate alerts.
- `display.clock_24h`: `true` for 24-hour time.
- Changes are picked up automatically within ~10 minutes; to apply now:
  `sudo systemctl restart homeboard`, then the page refreshes itself within a minute.

## Professor Hoot
An original pixel-art owl host in the corner. His speech bubble rotates every 15 seconds:
a greeting, your next event, a weather tip, the countdown and any weather alert.
Rename him or hide him with `"host": { "enabled": true, "name": "Professor Hoot" }` in config.json.

## Story time with Professor Hoot
Every December 1–25 he reads *A Christmas Carol* (public domain, from Project Gutenberg) a
passage at a time between 7 AM and 10 PM, paced to finish on Christmas Day. The Pi downloads
the book once into `cache/`. Add any Gutenberg plain-text book for other months:

```json
"readings": [
  { "title": "A Christmas Carol", "author": "Charles Dickens",
    "url": "https://www.gutenberg.org/cache/epub/46/pg46.txt",
    "start": "12-01", "end": "12-25", "hours": "07:00-22:00" },
  { "title": "The Legend of Sleepy Hollow", "author": "Washington Irving",
    "url": "https://www.gutenberg.org/cache/epub/41/pg41.txt",
    "start": "10-01", "end": "10-31" }
]
```
Set `"readings": []` to turn story time off.

## Digital rain screensaver
Runs for `duration_seconds` every `every_minutes`, and all night between `night_start` and
`night_end` (set those to `""` to skip the overnight run, or `"enabled": false` to turn it off).
Preview it anytime at `http://homeboard-node.local:8080/#rain`.

## Troubleshooting
- Server log: `journalctl -u homeboard -f`
- Errors fetching a calendar/feed show as tiny grey text in the bottom-right corner.
- Exit kiosk: `Alt+F4` (keyboard plugged in), or `pkill chromium` over SSH.
