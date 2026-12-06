#!/usr/bin/env python3
"""
HomeBoard - a self-hosted DAKboard replacement for Raspberry Pi.

Fetches calendars (iCal/ICS links), weather (Open-Meteo), NWS alerts and RSS news,
then serves a full-screen dashboard page at http://localhost:8080
Only needs Python 3.9+ and python3-dateutil (installed by install.sh).
"""
import json, os, re, sys, threading, time, html, logging
import urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, date, timedelta, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from zoneinfo import ZoneInfo

try:
    from dateutil.rrule import rrulestr
except ImportError:  # recurring events won't expand without it
    rrulestr = None

BASE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(BASE, "web")
CONFIG_PATH = os.environ.get("HOMEBOARD_CONFIG", os.path.join(BASE, "config.json"))
UA = "HomeBoard/1.0 (personal Raspberry Pi dashboard)"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("homeboard")


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def fetch(url, timeout=20, accept=None):
    if url.startswith("file://") or os.path.exists(url):
        path = url[7:] if url.startswith("file://") else url
        with open(path, "rb") as f:
            return f.read()
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Accept": accept} if accept else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- calendar (ICS)

def ics_unfold(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n[ \t]", "", text).split("\n")


def ics_unescape(v):
    return v.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def parse_line(line):
    # NAME;PARAM=VAL;PARAM2="x:y":VALUE  (colons can appear inside quoted params)
    in_q, split = False, None
    for i, ch in enumerate(line):
        if ch == '"':
            in_q = not in_q
        elif ch == ":" and not in_q:
            split = i
            break
    if split is None:
        return None, {}, ""
    head, value = line[:split], line[split + 1:]
    parts = head.split(";")
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return parts[0].upper(), params, value


def parse_dt(value, params, local_tz):
    """Returns (datetime-or-date, is_all_day). Timed values are tz-aware."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value[:8], "%Y%m%d").date(), True
    if value.endswith("Z"):
        return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc), False
    tz = local_tz
    if "TZID" in params:
        try:
            tz = ZoneInfo(params["TZID"])
        except Exception:
            tz = WINDOWS_TZ.get(params["TZID"], local_tz)
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=tz), False


# Outlook/Exchange feeds sometimes use Windows zone names
WINDOWS_TZ = {k: ZoneInfo(v) for k, v in {
    "Central Standard Time": "America/Chicago", "Eastern Standard Time": "America/New_York",
    "Mountain Standard Time": "America/Denver", "Pacific Standard Time": "America/Los_Angeles",
    "US Mountain Standard Time": "America/Phoenix", "UTC": "UTC",
}.items()}


def parse_duration(v):
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", v.strip())
    if not m:
        return timedelta(0)
    sign = -1 if m.group(1) == "-" else 1
    w, d, h, mi, s = (int(x) if x else 0 for x in m.groups()[1:])
    return sign * timedelta(weeks=w, days=d, hours=h, minutes=mi, seconds=s)


def parse_ics(text, local_tz):
    events, cur, depth = [], None, 0
    for line in ics_unfold(text):
        if line == "BEGIN:VEVENT":
            cur, depth = {"exdates": set(), "summary": ""}, 0
            continue
        if cur is None:
            continue
        if line.startswith("BEGIN:"):  # nested VALARM etc.
            depth += 1
            continue
        if line.startswith("END:") and depth:
            depth -= 1
            continue
        if line == "END:VEVENT":
            events.append(cur)
            cur = None
            continue
        if depth:
            continue
        name, params, value = parse_line(line)
        if name == "SUMMARY":
            cur["summary"] = ics_unescape(value)
        elif name == "LOCATION":
            cur["location"] = ics_unescape(value)
        elif name == "DTSTART":
            cur["start"], cur["all_day"] = parse_dt(value, params, local_tz)
        elif name == "DTEND":
            cur["end"], _ = parse_dt(value, params, local_tz)
        elif name == "DURATION":
            cur["duration"] = parse_duration(value)
        elif name == "RRULE":
            cur["rrule"] = value
        elif name == "EXDATE":
            for v in value.split(","):
                d, _ = parse_dt(v, params, local_tz)
                cur["exdates"].add(_key(d))
        elif name == "RECURRENCE-ID":
            d, _ = parse_dt(value, params, local_tz)
            cur["recurrence_id"] = _key(d)
        elif name == "UID":
            cur["uid"] = value
        elif name == "STATUS":
            cur["status"] = value.upper()
    return events


def _key(d):
    """Comparable key for matching EXDATE / RECURRENCE-ID to an occurrence."""
    if isinstance(d, datetime):
        return d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return d.strftime("%Y%m%d")


def _fix_until(rule, aware):
    def repl(m):
        v = m.group(1)
        if aware:
            if re.fullmatch(r"\d{8}", v):
                return "UNTIL=" + v + "T235959Z"
            return "UNTIL=" + (v if v.endswith("Z") else v + "Z")
        v = v.rstrip("Z")
        return "UNTIL=" + (v if "T" in v else v + "T235959")
    return re.sub(r"UNTIL=([0-9TZ]+)", repl, rule)


def _until_local(rule, tz):
    """Convert a UTC UNTIL into naive wall-clock time in tz (rule is expanded naive)."""
    def repl(m):
        v = m.group(1)
        if v.endswith("Z"):
            u = datetime.strptime(v[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
            return "UNTIL=" + u.astimezone(tz).strftime("%Y%m%dT%H%M%S")
        return "UNTIL=" + (v if "T" in v else v + "T235959")
    return re.sub(r"UNTIL=([0-9TZ]+)", repl, rule)


def expand_events(events, win_start, win_end, local_tz):
    """Yield (start, end, all_day, event) occurrences overlapping [win_start, win_end) (local dates)."""
    overrides = {}
    for e in events:
        if "recurrence_id" in e and e.get("uid"):
            overrides.setdefault(e["uid"], set()).add(e["recurrence_id"])

    ws = datetime.combine(win_start, datetime.min.time(), local_tz)
    we = datetime.combine(win_end, datetime.min.time(), local_tz)
    out = []
    for e in events:
        if "start" not in e or e.get("status") == "CANCELLED":
            continue
        start, all_day = e["start"], e["all_day"]
        if "end" in e:
            length = e["end"] - start
        elif "duration" in e:
            length = e["duration"]
        else:
            length = timedelta(days=1) if all_day else timedelta(0)

        starts = []
        if e.get("rrule") and "recurrence_id" not in e and rrulestr:
            try:
                if all_day:
                    dt0 = datetime.combine(start, datetime.min.time())
                    rule = rrulestr(_fix_until(e["rrule"], False), dtstart=dt0)
                    lo = datetime.combine(win_start, datetime.min.time()) - length - timedelta(days=1)
                    hi = datetime.combine(win_end, datetime.min.time())
                    starts = [d.date() for d in rule.between(lo, hi, inc=True)]
                else:
                    # expand in the event's own zone (naive wall-clock) so DST keeps the same local time
                    tz = start.tzinfo
                    naive0 = start.astimezone(tz).replace(tzinfo=None)
                    rule = rrulestr(_until_local(e["rrule"], tz), dtstart=naive0)
                    lo = (ws - length - timedelta(days=1)).astimezone(tz).replace(tzinfo=None)
                    hi = we.astimezone(tz).replace(tzinfo=None)
                    starts = [d.replace(tzinfo=tz) for d in rule.between(lo, hi, inc=True)]
            except Exception as ex:
                log.warning("RRULE problem on %r: %s", e.get("summary"), ex)
                starts = [start]
        else:
            starts = [start]

        skip = e["exdates"] | overrides.get(e.get("uid"), set()) if "recurrence_id" not in e else set()
        for s in starts:
            if _key(s) in skip:
                continue
            end = s + length
            if all_day:
                s_dt = datetime.combine(s, datetime.min.time(), local_tz)
                e_dt = datetime.combine(end, datetime.min.time(), local_tz)
            else:
                s_dt, e_dt = s, end
            if e_dt <= ws or s_dt >= we:
                if not (s_dt == e_dt and ws <= s_dt < we):
                    continue
            out.append((s_dt, e_dt, all_day, e))
    return out


def build_agenda(cfg):
    tz = ZoneInfo(cfg.get("timezone", "America/Chicago"))
    days = int(cfg.get("agenda_days", 5))
    today = datetime.now(tz).date()
    end = today + timedelta(days=days)
    buckets = {today + timedelta(days=i): [] for i in range(days)}
    errors = []
    for cal in cfg.get("calendars", []):
        try:
            text = fetch(cal["url"]).decode("utf-8", "replace")
            events = parse_ics(text, tz)
        except Exception as ex:
            errors.append(f"Calendar '{cal.get('name', '?')}': {ex}")
            log.warning("calendar %s failed: %s", cal.get("name"), ex)
            continue
        for s, e, all_day, ev in expand_events(events, today, end, tz):
            s_l, e_l = s.astimezone(tz), e.astimezone(tz)
            last = (e_l - timedelta(seconds=1)).date() if e_l > s_l else s_l.date()
            d = s_l.date()
            while d <= last:
                if d in buckets:
                    timed = not all_day and d == s_l.date()
                    buckets[d].append({
                        "title": ev["summary"] or "(no title)",
                        "allDay": not timed,
                        "time": s_l.strftime("%-I:%M %p") if timed else "All day",
                        "sort": s_l.timestamp() if timed else 0,
                        "color": cal.get("color", "#4caf50"),
                        "calendar": cal.get("name", ""),
                    })
                d += timedelta(days=1)
    agenda = []
    for d in sorted(buckets):
        # the same event on several shared calendars shows once, with each calendar's color
        merged = {}
        for ev in buckets[d]:
            k = (ev["title"].strip().lower(), ev["time"])
            if k in merged:
                if ev["color"] not in merged[k]["colors"]:
                    merged[k]["colors"].append(ev["color"])
                if ev["calendar"] and ev["calendar"] not in merged[k]["calendars"]:
                    merged[k]["calendars"].append(ev["calendar"])
            else:
                merged[k] = dict(ev, colors=[ev["color"]], calendars=[ev["calendar"]] if ev["calendar"] else [])
        evs = sorted(merged.values(), key=lambda x: (not x["allDay"], x["sort"], x["title"]))
        delta = (d - today).days
        label = "Today" if delta == 0 else "Tomorrow" if delta == 1 else d.strftime("%A")
        agenda.append({"date": d.isoformat(), "day": d.day, "label": label, "events": evs})
    return agenda, errors


# ---------------------------------------------------------------- weather + alerts

def get_weather(cfg):
    w = cfg["weather"]
    q = {
        "latitude": w["lat"], "longitude": w["lon"], "timezone": cfg.get("timezone", "auto"),
        "current": "temperature_2m,apparent_temperature,weather_code,is_day,relative_humidity_2m,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        "forecast_days": int(w.get("forecast_days", 4)),
        "temperature_unit": "fahrenheit" if w.get("units", "imperial") == "imperial" else "celsius",
        "wind_speed_unit": "mph" if w.get("units", "imperial") == "imperial" else "kmh",
    }
    data = json.loads(fetch("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q)))
    c, d = data["current"], data["daily"]
    days = []
    for i, day in enumerate(d["time"]):
        dd = date.fromisoformat(day)
        days.append({
            "label": "Today" if i == 0 else dd.strftime("%a"),
            "code": d["weather_code"][i], "hi": round(d["temperature_2m_max"][i]),
            "lo": round(d["temperature_2m_min"][i]), "pop": d["precipitation_probability_max"][i],
        })
    return {
        "temp": round(c["temperature_2m"]), "feels": round(c["apparent_temperature"]),
        "code": c["weather_code"], "isDay": bool(c["is_day"]), "humidity": c["relative_humidity_2m"],
        "wind": round(c["wind_speed_10m"]), "days": days,
        "sunrise": d["sunrise"][0][-5:], "sunset": d["sunset"][0][-5:],
    }


def get_alerts(cfg):
    w = cfg["weather"]
    url = f"https://api.weather.gov/alerts/active?point={w['lat']:.4f},{w['lon']:.4f}"
    data = json.loads(fetch(url, accept="application/geo+json"))
    alerts = []
    for f in data.get("features", []):
        p = f["properties"]
        exp = p.get("ends") or p.get("expires")
        alerts.append({
            "event": p.get("event", "Alert"), "headline": p.get("headline", ""),
            "description": re.sub(r"\s+", " ", p.get("description") or "")[:400],
            "severity": p.get("severity", ""),
            "expires": datetime.fromisoformat(exp).strftime("%b %-d %-I:%M %p") if exp else "",
        })
    return alerts[: int(cfg.get("max_alerts", 3))]


# ---------------------------------------------------------------- news (RSS / Atom)

def strip_html(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def get_news(cfg):
    items = []
    for feed in cfg.get("news_feeds", []):
        try:
            root = ET.fromstring(fetch(feed["url"]))
        except Exception as ex:
            log.warning("feed %s failed: %s", feed.get("name"), ex)
            continue
        ns = {"a": "http://www.w3.org/2005/Atom"}
        nodes = root.findall(".//item") or root.findall(".//a:entry", ns)
        for n in nodes[: int(feed.get("max", 8))]:
            title = n.findtext("title") or n.findtext("a:title", namespaces=ns) or ""
            desc = n.findtext("description") or n.findtext("a:summary", namespaces=ns) or ""
            desc = strip_html(desc)
            if len(desc) > 320:
                desc = desc[:317].rsplit(" ", 1)[0] + "…"
            items.append({"source": feed.get("name", ""), "title": strip_html(title), "summary": desc})
    return items


# ---------------------------------------------------------------- reading (public-domain books)

BOOKS = {}  # url -> {"passages": [(section, text)]}
DEFAULT_READINGS = [  # used when config.json has no "readings" list; set "readings": [] to turn off
    {"title": "A Christmas Carol", "author": "Charles Dickens",
     "url": "https://www.gutenberg.org/cache/epub/46/pg46.txt",
     "start": "12-01", "end": "12-25", "hours": "07:00-22:00",
     "begin": "2026-12-06"},  # first year only: start from page one on Dec 6
]
CACHE_DIR = os.path.join(BASE, "cache")
HEADING = re.compile(r"^(STAVE|CHAPTER|BOOK|PART)\b[ .IVXLCDM0-9A-Z,\-—:']*$")


def gutenberg_body(text):
    s = re.search(r"\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG.*?\*\*\*", text, re.I | re.S)
    e = re.search(r"\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG", text, re.I)
    return text[s.end() if s else 0: e.start() if e else len(text)]


def split_passages(text, target=230, hard=330):
    body = gutenberg_body(text).replace("\r\n", "\n")
    lines = body.split("\n")
    heads = [i for i, l in enumerate(lines) if HEADING.match(l.strip())]
    start = 0
    if heads:  # skip the table of contents: start at the LAST copy of the first heading
        key = lambda i: " ".join(lines[i].split()[:2]).rstrip(".").upper()
        start = max(i for i in heads if key(i) == key(heads[0]))
    section, passages, para = "", [], []

    def flush_para():
        txt = re.sub(r"\s+", " ", " ".join(para)).strip().replace("_", "")
        para.clear()
        if not txt:
            return
        buf = ""
        for sent in re.split(r"(?<=[.!?;])\s+(?=[\"'‘“A-Z])", txt):
            while len(sent) > hard:  # very long sentence: cut at a word boundary
                cut = sent.rfind(" ", 0, hard)
                cut = cut if cut > 0 else hard
                if buf:
                    passages.append((section, buf)); buf = ""
                passages.append((section, sent[:cut].strip() + " …")); sent = sent[cut:].strip()
            if buf and len(buf) + len(sent) + 1 > target:
                passages.append((section, buf)); buf = ""
            buf = (buf + " " + sent).strip()
        if buf:
            passages.append((section, buf))

    pending_title = False
    for l in lines[start:]:
        t = l.strip()
        if HEADING.match(t):
            flush_para(); section = t.rstrip(".").title(); pending_title = True
            continue
        if pending_title and t:
            if t.isupper() and len(t) < 60:  # "MARLEY'S GHOST." subtitle under the heading
                section += ": " + t.rstrip(".").title()
                pending_title = False
                continue
            pending_title = False
        if not t:
            flush_para()
        else:
            para.append(t)
    flush_para()
    return passages


def load_book(book, allow_fetch=True):
    url = book["url"]
    if url in BOOKS:
        return BOOKS[url]
    if not allow_fetch:
        raise ValueError("book still downloading")
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9]+", "_", url)[-80:] + ".txt")
    if not os.path.exists(path):
        data = fetch(url, timeout=60)
        with open(path, "wb") as f:
            f.write(data)
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        passages = split_passages(f.read())
    if not passages:
        raise ValueError("no text found")
    BOOKS[url] = {"passages": passages}
    log.info("loaded %r: %d passages", book.get("title"), len(passages))
    return BOOKS[url]


def _in_period(today, start, end):
    s, e = (tuple(map(int, x.split("-"))) for x in (start, end))
    t = (today.month, today.day)
    return s <= t <= e if s <= e else (t >= s or t <= e)


def current_reading(cfg):
    """Pick the active book and the passage for right now, paced to finish on the end date."""
    tz = ZoneInfo(cfg.get("timezone", "America/Chicago"))
    now = datetime.now(tz)
    for book in cfg.get("readings", DEFAULT_READINGS):
        if not _in_period(now.date(), book.get("start", "01-01"), book.get("end", "12-31")):
            continue
        b = load_book(book, allow_fetch=False)
        sm, sd = map(int, book.get("start", "01-01").split("-"))
        em, ed = map(int, book.get("end", "12-31").split("-"))
        y0 = now.year if (now.month, now.day) >= (sm, sd) else now.year - 1
        first = date(y0, sm, sd)
        last = date(y0 if (em, ed) >= (sm, sd) else y0 + 1, em, ed)
        if book.get("begin"):  # one-time later start (e.g. setting this up mid-month)
            b0 = date.fromisoformat(book["begin"])
            if first <= b0 <= last:
                if now.date() < b0:
                    continue  # not started yet this year
                first = b0
        h0, h1 = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in book.get("hours", "07:00-22:00").split("-"))
        per_day = max(h1 - h0, 1)
        days = (last - first).days + 1
        mins_today = min(max(now.hour * 60 + now.minute - h0, 0), per_day)
        done = (now.date() - first).days * per_day + mins_today
        frac = min(done / (days * per_day), 1.0)
        n = len(b["passages"])
        i = min(int(frac * n), n - 1)
        section, text = b["passages"][i]
        return {"title": book.get("title", ""), "author": book.get("author", ""), "section": section,
                "text": text, "progress": round(frac * 100, 1), "index": i, "total": n}
    return None


# ---------------------------------------------------------------- refresh loop

STATE = {"agenda": [], "weather": None, "alerts": [], "news": [], "errors": {}, "updated": None}
LOCK = threading.Lock()
JOBS = {  # name: (function, refresh seconds)
    "agenda": (lambda c: build_agenda(c), 600),
    "weather": (get_weather, 900),
    "alerts": (get_alerts, 300),
    "news": (get_news, 1800),
    "books": (lambda c: [load_book(b) for b in c.get("readings", DEFAULT_READINGS)], 3600),
}


def refresher():
    last = {k: 0 for k in JOBS}
    while True:
        try:
            cfg = load_config()
        except Exception as ex:
            log.error("config.json problem: %s", ex)
            time.sleep(30)
            continue
        for name, (fn, every) in JOBS.items():
            if name in ("weather", "alerts") and "weather" not in cfg:
                continue
            if time.time() - last[name] < every:
                continue
            try:
                result = fn(cfg)
                with LOCK:
                    if name == "books":
                        pass
                    elif name == "agenda":
                        STATE["agenda"], cal_errs = result
                        STATE["errors"]["calendar"] = "; ".join(cal_errs) or None
                    else:
                        STATE[name] = result
                        STATE["errors"][name] = None
                    STATE["updated"] = datetime.now().isoformat(timespec="seconds")
                last[name] = time.time()
            except Exception as ex:  # keep showing the last good data
                log.warning("%s refresh failed: %s", name, ex)
                with LOCK:
                    STATE["errors"][name] = str(ex)
                last[name] = time.time() - every + 60  # retry in a minute
        time.sleep(5)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB, **kw)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/data"):
            try:
                cfg = load_config()
            except Exception:
                cfg = {}
            try:
                reading = current_reading(cfg)
                read_err = None
            except Exception as ex:  # e.g. book not downloaded yet / offline
                reading, read_err = None, f"Reading: {ex}"
            with LOCK:
                payload = dict(STATE, reading=reading, countdowns=cfg.get("countdowns", []),
                               display=cfg.get("display", {}), timezone=cfg.get("timezone"),
                               screensaver=cfg.get("screensaver", {}), host=cfg.get("host", {}))
                if read_err:
                    payload["errors"] = dict(payload["errors"], reading=read_err)
                body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()


def main():
    cfg = load_config()
    threading.Thread(target=refresher, daemon=True).start()
    host, port = cfg.get("host", "0.0.0.0"), int(cfg.get("port", 8080))
    log.info("HomeBoard running at http://%s:%d", host, port)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
