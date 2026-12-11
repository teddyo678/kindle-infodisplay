#!/usr/bin/env python3
"""
Kindle-Infodisplay – Bild-Generator
====================================
Erzeugt ein Graustufenbild (1072 x 1448, passend für den Kindle Paperwhite 4)
mit Wettervorhersage, Terminen aus dem Google-Kalender, Müllabfuhr-Terminen
und der Uhrzeit der letzten Aktualisierung.

Der Kindle holt das Bild einmal pro Stunde und schläft dazwischen. Den
Akkustand zeichnet er beim Abholen selbst ein. Dafür legt dieses Skript kleine
Ziffernbilder ("Sprites") und eine layout.conf mit der Position ab.

Einstellungen über Umgebungsvariablen (im GitHub-Workflow gesetzt):
  ORT_NAME        Anzeigename des Orts            (Standard: Belm)
  LAT / LON       Koordinaten für das Wetter      (Standard: Belm)
  CALENDAR_URLS   Geheime iCal-Adresse(n) des Google-Kalenders,
                  mehrere durch Leerzeichen oder Zeilenumbruch getrennt
  MUELL_ICS_URL   iCal-Adresse des Abfallkalenders (optional)
                  Alternativ: Datei "muell.ics" ins Repository hochladen
  DASH_TOKEN      Geheimer Ordnername, unter dem das Bild veröffentlicht wird
  OUTPUT_DIR      Ausgabeordner                   (Standard: public)
"""

import datetime as dt
import glob
import json
import math
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------- Grundwerte
TZ = ZoneInfo("Europe/Berlin")
W, H = 1072, 1448          # Kindle Paperwhite 4, Hochformat
M = 44                     # Rand
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

ORT_NAME = os.environ.get("ORT_NAME", "Belm")
LAT = float(os.environ.get("LAT", "52.3006"))
LON = float(os.environ.get("LON", "8.1339"))
TERMIN_TAGE = int(os.environ.get("TERMIN_TAGE", "21"))

WOCHENTAGE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
WT_KURZ = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
          "August", "September", "Oktober", "November", "Dezember"]

# Erkennt Müll-Termine (auch wenn sie im normalen Google-Kalender stehen)
MUELL_REGEX = re.compile(
    r"(rest|bio|sperr|haus)müll|müllabfuhr|\bmüll\b|abfall|tonne\b|tonnen\b|altpapier|papiertonne|"
    r"gelbe[rn]?\s+(sack|säcke|tonne)|wertstoff|grünschnitt|grünabfall|schadstoff|"
    r"(weihnachts|tannen)baum-?(abfuhr|sammlung)", re.IGNORECASE)

BLACK, DARK, MID, LIGHT, WHITE = 0, 70, 140, 205, 255


# ---------------------------------------------------------------- Schriften
def _font_path(name):
    for base in ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu",
                 "/usr/share/fonts/TTF", SCRIPT_DIR):
        p = os.path.join(base, name)
        if os.path.exists(p):
            return p
    hits = glob.glob(f"/usr/share/fonts/**/{name}", recursive=True)
    if hits:
        return hits[0]
    raise FileNotFoundError(f"Schrift {name} nicht gefunden")


_font_cache = {}


def font(size, bold=False, cond=False):
    name = "DejaVuSans"
    if cond:
        name += "Condensed"
    if bold:
        name += "-Bold"
    key = (name, size)
    if key not in _font_cache:
        try:
            _font_cache[key] = ImageFont.truetype(_font_path(name + ".ttf"), size)
        except Exception:
            _font_cache[key] = ImageFont.truetype(_font_path("DejaVuSans.ttf"), size)
    return _font_cache[key]


def text_w(d, txt, f):
    return d.textlength(txt, font=f)


def fit(d, txt, f, max_w):
    """Text auf max_w Pixel kürzen (mit …)."""
    if text_w(d, txt, f) <= max_w:
        return txt
    while txt and text_w(d, txt + "…", f) > max_w:
        txt = txt[:-1]
    return txt.rstrip() + "…"


# ---------------------------------------------------------------- Netzwerk
def fetch(url, timeout=25):
    url = url.strip()
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if os.path.exists(url):                       # lokale Datei (zum Testen)
        with open(url, "rb") as fh:
            return fh.read()
    req = urllib.request.Request(url, headers={"User-Agent": "kindle-infodisplay/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- Wetter
WETTER_QUELLE = ""      # wird beim Abruf gesetzt (für das Protokoll)


def get_weather():
    """Wetter holen: zuerst Open-Meteo, bei Problemen Bright Sky (Deutscher Wetterdienst).

    Open-Meteo begrenzt kostenlose Abrufe pro IP-Adresse. GitHub-Server teilen sich
    ihre Adressen mit sehr vielen anderen Nutzern, deshalb kommt dort zeitweise
    "HTTP 429 – Daily API request limit exceeded", obwohl wir selbst kaum abrufen.
    """
    global WETTER_QUELLE
    test = os.environ.get("TEST_WEATHER_FILE")
    if test:
        with open(test, encoding="utf-8") as fh:
            WETTER_QUELLE = "Testdatei"
            return json.load(fh)
    fehler = []
    if os.environ.get("WETTER_QUELLE", "").lower() != "brightsky":
        for versuch in range(2):
            try:
                w = get_weather_openmeteo()
                WETTER_QUELLE = "Open-Meteo"
                return w
            except urllib.error.HTTPError as ex:
                fehler.append(f"Open-Meteo HTTP {ex.code}")
                print(f"Open-Meteo: HTTP {ex.code} {ex.reason}", file=sys.stderr)
                if ex.code == 429:      # Limit erreicht: Wiederholen bringt nichts
                    break
            except Exception as ex:
                fehler.append(f"Open-Meteo {type(ex).__name__}")
                print(f"Open-Meteo: {ex!r}", file=sys.stderr)
            time.sleep(5)
    try:
        w = get_weather_brightsky()
        WETTER_QUELLE = "Bright Sky (DWD)"
        return w
    except Exception as ex:
        fehler.append(f"Bright Sky {type(ex).__name__}")
        traceback.print_exc()
    raise RuntimeError("; ".join(fehler))


def get_weather_openmeteo():
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={LAT}&longitude={LON}"
           "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day,relative_humidity_2m"
           "&hourly=temperature_2m,weather_code,precipitation_probability,is_day"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
           "precipitation_sum,sunrise,sunset"
           "&timezone=Europe%2FBerlin&forecast_days=7&wind_speed_unit=kmh")
    return json.loads(fetch(url))


def sun_times(day, lat, lon):
    """Sonnenauf- und -untergang (Ortszeit) nach der NOAA-Näherung, auf ~1–2 min genau."""
    n = day.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    c = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)
    ha = math.degrees(math.acos(max(-1.0, min(1.0, c))))
    mitternacht = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc)
    auf = mitternacht + dt.timedelta(minutes=720 - 4 * (lon + ha) - eqt)
    unter = mitternacht + dt.timedelta(minutes=720 - 4 * (lon - ha) - eqt)
    return auf.astimezone(TZ), unter.astimezone(TZ)


# Bright-Sky-Symbole -> WMO-Wettercodes (wie bei Open-Meteo)
BS_ICON = {
    "clear-day": 0, "clear-night": 0, "partly-cloudy-day": 2, "partly-cloudy-night": 2,
    "cloudy": 3, "fog": 45, "wind": 3, "sleet": 71, "snow": 73, "hail": 96, "thunderstorm": 95,
}


def _bs_code(r):
    icon = r.get("icon")
    if icon == "rain":
        mm = r.get("precipitation") or 0
        return 65 if mm >= 4 else 63 if mm >= 1 else 61
    return BS_ICON.get(icon, 3)


def get_weather_brightsky():
    """Holt die DWD-Vorhersage (MOSMIX) über api.brightsky.dev und baut daraus
    dieselbe Struktur, die Open-Meteo liefert – der Rest des Skripts bleibt gleich."""
    heute = dt.datetime.now(TZ).date()
    if os.environ.get("TEST_NOW"):
        heute = dt.datetime.fromisoformat(os.environ["TEST_NOW"]).date()
    test = os.environ.get("TEST_BRIGHTSKY_FILE")
    if test:
        with open(test, encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        url = ("https://api.brightsky.dev/weather"
               f"?lat={LAT}&lon={LON}&date={heute.isoformat()}"
               f"&last_date={(heute + dt.timedelta(days=8)).isoformat()}&tz=Europe%2FBerlin")
        data = json.loads(fetch(url))

    rows = []
    for r in data.get("weather", []):
        if r.get("temperature") is None:
            continue
        t = dt.datetime.fromisoformat(r["timestamp"]).astimezone(TZ)
        rows.append((t, r))
    rows.sort(key=lambda x: x[0])
    if len(rows) < 24:
        raise ValueError(f"zu wenige Stundenwerte ({len(rows)})")

    sonne = {}
    def is_day(t):
        if t.date() not in sonne:
            sonne[t.date()] = sun_times(t.date(), LAT, LON)
        auf, unter = sonne[t.date()]
        return 1 if auf <= t < unter else 0

    hourly = {"time": [], "temperature_2m": [], "weather_code": [], "precipitation_probability": [], "is_day": []}
    for t, r in rows:
        hourly["time"].append(t.strftime("%Y-%m-%dT%H:%M"))
        hourly["temperature_2m"].append(r["temperature"])
        hourly["weather_code"].append(_bs_code(r))
        hourly["precipitation_probability"].append(int(r.get("precipitation_probability") or 0))
        hourly["is_day"].append(is_day(t))

    # aktueller Wert: die Stunde, die gerade läuft
    jetzt = dt.datetime.now(TZ)
    if os.environ.get("TEST_NOW"):
        jetzt = dt.datetime.fromisoformat(os.environ["TEST_NOW"]).replace(tzinfo=TZ)
    cur_t, cur_r = min(rows, key=lambda x: abs((x[0] - jetzt).total_seconds()))
    temp = cur_r["temperature"]
    wind = cur_r.get("wind_speed") or 0          # km/h
    gefuehlt = temp
    if temp <= 10 and wind > 4.8:                # Windchill
        v = wind ** 0.16
        gefuehlt = 13.12 + 0.6215 * temp - 11.37 * v + 0.3965 * temp * v
    current = {
        "temperature_2m": temp, "apparent_temperature": gefuehlt, "weather_code": _bs_code(cur_r),
        "wind_speed_10m": wind, "is_day": is_day(jetzt), "relative_humidity_2m": cur_r.get("relative_humidity"),
    }

    daily = {k: [] for k in ("time", "weather_code", "temperature_2m_max", "temperature_2m_min",
                             "precipitation_probability_max", "precipitation_sum", "sunrise", "sunset")}
    for k in range(7):
        tag = heute + dt.timedelta(days=k)
        rs = [r for t, r in rows if t.date() == tag]
        if len(rs) < 12:
            break
        tags = [r for t, r in rows if t.date() == tag and 7 <= t.hour <= 20] or rs
        auf, unter = sun_times(tag, LAT, LON)
        daily["time"].append(tag.isoformat())
        daily["weather_code"].append(max(_bs_code(r) for r in tags))
        daily["temperature_2m_max"].append(max(r["temperature"] for r in rs))
        daily["temperature_2m_min"].append(min(r["temperature"] for r in rs))
        daily["precipitation_probability_max"].append(max(int(r.get("precipitation_probability") or 0) for r in rs))
        daily["precipitation_sum"].append(sum(r.get("precipitation") or 0 for r in rs))
        daily["sunrise"].append(auf.strftime("%Y-%m-%dT%H:%M"))
        daily["sunset"].append(unter.strftime("%Y-%m-%dT%H:%M"))
    if len(daily["time"]) < 2:
        raise ValueError("zu wenige Tageswerte")
    return {"current": current, "hourly": hourly, "daily": daily}


WMO_TEXT = {
    0: "Klar", 1: "Überwiegend klar", 2: "Teils bewölkt", 3: "Bedeckt",
    45: "Nebel", 48: "Reifnebel",
    51: "Leichter Niesel", 53: "Nieselregen", 55: "Starker Niesel",
    56: "Gefrierender Niesel", 57: "Gefrierender Niesel",
    61: "Leichter Regen", 63: "Regen", 65: "Starker Regen",
    66: "Gefrierender Regen", 67: "Gefrierender Regen",
    71: "Leichter Schneefall", 73: "Schneefall", 75: "Starker Schneefall", 77: "Schneegriesel",
    80: "Regenschauer", 81: "Regenschauer", 82: "Starke Schauer",
    85: "Schneeschauer", 86: "Schneeschauer",
    95: "Gewitter", 96: "Gewitter mit Hagel", 99: "Gewitter mit Hagel",
}


def wmo_kind(code):
    if code in (0,):
        return "clear"
    if code in (1, 2):
        return "partly"
    if code == 3:
        return "cloudy"
    if code in (45, 48):
        return "fog"
    if code in (51, 53, 55, 56, 57):
        return "drizzle"
    if code in (61, 63, 65, 66, 67, 80, 81, 82):
        return "rain"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "thunder"
    return "cloudy"


# ---------------------------------------------------------------- Wetter-Symbole
def _cloud(d, x, y, s, fill=WHITE, outline=BLACK, lw=None):
    """Wolke in Box (x, y, s breit, ~0.62 s hoch)."""
    lw = lw or max(2, int(s / 28))
    parts = [
        (x + 0.10 * s, y + 0.30 * s, x + 0.48 * s, y + 0.68 * s),
        (x + 0.30 * s, y + 0.08 * s, x + 0.74 * s, y + 0.52 * s),
        (x + 0.56 * s, y + 0.26 * s, x + 0.92 * s, y + 0.62 * s),
    ]
    base = (x + 0.28 * s, y + 0.40 * s, x + 0.74 * s, y + 0.68 * s)
    # Umriss: Teile mit dicker Linie, dann innen weiß füllen
    for (a, b, c, e) in parts:
        d.ellipse((a - lw, b - lw, c + lw, e + lw), fill=outline)
    d.rectangle((base[0], base[1] - lw, base[2], base[3] + lw), fill=outline)
    for p in parts:
        d.ellipse(p, fill=fill)
    d.rectangle(base, fill=fill)


def _sun(d, cx, cy, r, rays=True):
    lw = max(2, int(r / 6))
    if rays:
        import math
        for i in range(8):
            a = i * math.pi / 4
            r1, r2 = r * 1.35, r * 1.8
            d.line((cx + r1 * math.cos(a), cy + r1 * math.sin(a),
                    cx + r2 * math.cos(a), cy + r2 * math.sin(a)), fill=BLACK, width=lw)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=BLACK)
    d.ellipse((cx - r + lw, cy - r + lw, cx + r - lw, cy + r - lw), fill=LIGHT)


def _moon(d, cx, cy, r, bg=WHITE):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=DARK)
    d.ellipse((cx - r * 0.35, cy - r * 1.05, cx + r * 1.35, cy + r * 0.65), fill=bg)


def weather_icon(d, kind, x, y, s, day=True):
    """Zeichnet ein Wettersymbol in ein Quadrat (x, y, Kantenlänge s)."""
    lw = max(2, int(s / 26))
    if kind == "clear":
        if day:
            _sun(d, x + s / 2, y + s / 2, s * 0.22)
        else:
            _moon(d, x + s / 2, y + s / 2, s * 0.30)
        return
    if kind == "partly":
        if day:
            _sun(d, x + s * 0.36, y + s * 0.34, s * 0.16)
        else:
            _moon(d, x + s * 0.36, y + s * 0.32, s * 0.20)
        _cloud(d, x + s * 0.12, y + s * 0.36, s * 0.84)
        return
    if kind == "fog":
        _cloud(d, x + s * 0.06, y + s * 0.08, s * 0.88)
        for i, yy in enumerate((0.70, 0.80, 0.90)):
            off = 0.10 if i % 2 else 0.0
            d.line((x + s * (0.12 + off), y + s * yy, x + s * (0.88 - 0.1 + off), y + s * yy),
                   fill=BLACK, width=lw)
        return
    # alles mit Wolke oben
    cloud_fill = MID if kind in ("rain", "thunder") else WHITE
    _cloud(d, x + s * 0.06, y + s * 0.02, s * 0.88, fill=cloud_fill if kind != "cloudy" else LIGHT)
    if kind == "cloudy":
        return
    if kind in ("rain", "drizzle"):
        n = 3 if kind == "rain" else 3
        for i in range(n):
            bx = x + s * (0.30 + i * 0.20)
            by = y + s * 0.64
            ln = s * (0.22 if kind == "rain" else 0.10)
            d.line((bx, by, bx - s * 0.06, by + ln), fill=BLACK, width=lw + (1 if kind == "rain" else 0))
            if kind == "drizzle":
                d.line((bx - s * 0.08, by + s * 0.16, bx - s * 0.11, by + s * 0.24), fill=BLACK, width=lw)
        return
    if kind == "snow":
        for i, (fx, fy) in enumerate(((0.30, 0.74), (0.52, 0.86), (0.72, 0.74))):
            cx, cy, r = x + s * fx, y + s * fy, s * 0.07
            for a, b in ((r, 0), (0, r), (r * 0.7, r * 0.7), (r * 0.7, -r * 0.7)):
                d.line((cx - a, cy - b, cx + a, cy + b), fill=BLACK, width=max(2, lw - 1))
        return
    if kind == "thunder":
        pts = [(0.52, 0.56), (0.38, 0.80), (0.50, 0.80), (0.42, 0.98), (0.66, 0.70), (0.53, 0.70), (0.62, 0.56)]
        d.polygon([(x + s * a, y + s * b) for a, b in pts], fill=BLACK)
        return


# ---------------------------------------------------------------- iCal
def _unfold(text):
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _split_prop(line):
    # Name;Param=x;Param=y:Wert   (Doppelpunkt in Anführungszeichen beachten)
    inq = False
    for i, ch in enumerate(line):
        if ch == '"':
            inq = not inq
        elif ch == ":" and not inq:
            head, val = line[:i], line[i + 1:]
            break
    else:
        return None, {}, ""
    parts = head.split(";")
    name = parts[0].upper()
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v.strip('"')
    return name, params, val


WIN_TZ = {"W. Europe Standard Time": "Europe/Berlin", "Central Europe Standard Time": "Europe/Berlin",
          "Romance Standard Time": "Europe/Paris", "GMT Standard Time": "Europe/London",
          "UTC": "UTC", "Coordinated Universal Time": "UTC"}


def _tz(name):
    if not name:
        return TZ
    name = WIN_TZ.get(name, name)
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ


def _parse_dt(val, params):
    """-> (datetime aware | date, ist_ganztägig)"""
    val = val.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", val):
        return dt.date(int(val[:4]), int(val[4:6]), int(val[6:8])), True
    m = re.fullmatch(r"(\d{8})T(\d{6})(Z?)", val)
    if not m:
        raise ValueError(val)
    d, t, z = m.groups()
    naive = dt.datetime(int(d[:4]), int(d[4:6]), int(d[6:8]), int(t[:2]), int(t[2:4]), int(t[4:6]))
    if z:
        return naive.replace(tzinfo=dt.timezone.utc), False
    return naive.replace(tzinfo=_tz(params.get("TZID"))), False


def _unescape(s):
    return s.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip()


def _parse_duration(s):
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", s.strip())
    if not m:
        return None
    sign, w, d, h, mi, se = m.groups()
    td = dt.timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0),
                      minutes=int(mi or 0), seconds=int(se or 0))
    return -td if sign == "-" else td


def parse_ics(text):
    events, cur = [], None
    depth_other = 0
    for line in _unfold(text):
        if not line:
            continue
        up = line.upper()
        if up == "BEGIN:VEVENT":
            cur = {"exdates": [], "rrule": None, "status": "", "summary": "", "rid": None}
            continue
        if up == "END:VEVENT":
            if cur is not None and "start" in cur:
                events.append(cur)
            cur = None
            continue
        if cur is None:
            continue
        if up.startswith("BEGIN:"):          # z. B. VALARM ignorieren
            depth_other += 1
            continue
        if up.startswith("END:"):
            depth_other = max(0, depth_other - 1)
            continue
        if depth_other:
            continue
        name, params, val = _split_prop(line)
        try:
            if name == "SUMMARY":
                cur["summary"] = _unescape(val)
            elif name == "UID":
                cur["uid"] = val.strip()
            elif name == "STATUS":
                cur["status"] = val.strip().upper()
            elif name == "DTSTART":
                cur["start"], cur["allday"] = _parse_dt(val, params)
            elif name == "DTEND":
                cur["end"], _ = _parse_dt(val, params)
            elif name == "DURATION":
                cur["duration"] = _parse_duration(val)
            elif name == "RRULE":
                cur["rrule"] = val.strip()
            elif name == "EXDATE":
                for v in val.split(","):
                    cur["exdates"].append(_parse_dt(v, params)[0])
            elif name == "RECURRENCE-ID":
                cur["rid"] = _parse_dt(val, params)[0]
        except Exception:
            pass
    return events


def _as_dt(x):
    """date -> Mitternacht lokal (aware), datetime -> lokal"""
    if isinstance(x, dt.datetime):
        return x.astimezone(TZ)
    return dt.datetime(x.year, x.month, x.day, tzinfo=TZ)


def _key(x):
    return _as_dt(x).replace(second=0, microsecond=0)


def expand_events(events, win_start, win_end):
    """Wiederkehrende Termine auflösen -> Liste dict(start, end, allday, summary)."""
    overrides = {}
    for e in events:
        if e.get("rid") is not None:
            overrides.setdefault(e.get("uid"), {})[_key(e["rid"])] = e
    out = []

    def add(e, start):
        allday = e.get("allday", False)
        if "end" in e:
            dur = _as_dt(e["end"]) - _as_dt(e["start"])
        elif e.get("duration") is not None:
            dur = e["duration"]
        else:
            dur = dt.timedelta(days=1) if allday else dt.timedelta(0)
        s = _as_dt(start)
        out.append({"start": s, "end": s + dur, "allday": allday, "summary": e.get("summary") or "(ohne Titel)"})

    for e in events:
        if e.get("rid") is not None:
            if e.get("status") != "CANCELLED":
                if win_start - dt.timedelta(days=2) <= _as_dt(e["start"]) <= win_end:
                    add(e, e["start"])
            continue
        if e.get("status") == "CANCELLED":
            continue
        start = e["start"]
        if not e.get("rrule"):
            if _as_dt(start) <= win_end and _as_dt(e.get("end", start)) >= win_start - dt.timedelta(days=1):
                add(e, start)
            continue
        rule = e["rrule"]
        allday = isinstance(start, dt.date) and not isinstance(start, dt.datetime)
        if allday:
            rule = re.sub(r"UNTIL=(\d{8})T\d{6}Z?", r"UNTIL=\1", rule)
            dstart = dt.datetime(start.year, start.month, start.day)
            ws, we = win_start.replace(tzinfo=None) - dt.timedelta(days=1), win_end.replace(tzinfo=None)
        else:
            rule = re.sub(r"UNTIL=(\d{8})(;|$)", r"UNTIL=\1T235959Z\2", rule)
            rule = re.sub(r"UNTIL=(\d{8}T\d{6})(;|$)", r"UNTIL=\1Z\2", rule)
            dstart = start
            ws, we = win_start - dt.timedelta(days=1), win_end
        try:
            occ = rrulestr(rule, dtstart=dstart).between(ws, we, inc=True)
        except Exception:
            continue
        ex = {_key(x) for x in e["exdates"]}
        ov = overrides.get(e.get("uid"), {})
        for o in occ:
            o2 = o.date() if allday else o
            k = _key(o2)
            if k in ex or k in ov:
                continue
            add(e, o2)
    return out


def load_calendar_events(urls, win_start, win_end, errors):
    all_ev = []
    for u in urls:
        try:
            text = fetch(u).decode("utf-8", errors="replace")
            all_ev += expand_events(parse_ics(text), win_start, win_end)
        except Exception as ex:
            errors.append(f"Kalender: {type(ex).__name__}")
            traceback.print_exc()
    return all_ev


def is_muell(summary):
    return bool(MUELL_REGEX.search(summary))


# ---------------------------------------------------------------- Zeichnen
def day_label(day, today):
    delta = (day - today).days
    if delta == 0:
        return "Heute"
    if delta == 1:
        return "Morgen"
    return f"{WT_KURZ[day.weekday()]} {day.day:02d}.{day.month:02d}."


def draw_battery_icon(d, x, y, w=62, h=32):
    d.rounded_rectangle((x, y, x + w, y + h), radius=5, outline=BLACK, width=4)
    d.rectangle((x + w, y + h * 0.3, x + w + 7, y + h * 0.7), fill=BLACK)


def draw_house(d, x, y, s):
    lw = max(2, int(s / 12))
    d.polygon([(x, y + s * 0.45), (x + s / 2, y), (x + s, y + s * 0.45)], fill=BLACK)
    d.rectangle((x + s * 0.14, y + s * 0.42, x + s * 0.86, y + s), fill=BLACK)
    d.rectangle((x + s * 0.14 + lw, y + s * 0.45, x + s * 0.86 - lw, y + s - lw), fill=WHITE)
    d.rectangle((x + s * 0.42, y + s * 0.66, x + s * 0.58, y + s), fill=BLACK)


def draw_bin(d, x, y, s, gray):
    """Mülltonne als kleines Symbol, Füllung in Graustufe."""
    lw = max(2, int(s / 14))
    d.rectangle((x + s * 0.08, y + s * 0.12, x + s * 0.92, y + s * 0.24), fill=BLACK)      # Deckel
    d.rectangle((x + s * 0.40, y + s * 0.04, x + s * 0.60, y + s * 0.12), fill=BLACK)      # Griff
    body = [(x + s * 0.16, y + s * 0.26), (x + s * 0.84, y + s * 0.26),
            (x + s * 0.76, y + s * 0.98), (x + s * 0.24, y + s * 0.98)]
    d.polygon(body, fill=BLACK)
    inner = [(x + s * 0.16 + lw, y + s * 0.26 + lw), (x + s * 0.84 - lw, y + s * 0.26 + lw),
             (x + s * 0.76 - lw, y + s * 0.98 - lw), (x + s * 0.24 + lw, y + s * 0.98 - lw)]
    d.polygon(inner, fill=gray)


def muell_gray(summary):
    s = summary.lower()
    if "rest" in s or "grau" in s or "schwarz" in s:
        return DARK
    if "bio" in s or "braun" in s or "grün" in s:
        return MID
    if "papier" in s or "blau" in s or "ppk" in s:
        return 165
    if "gelb" in s or "wertstoff" in s or "verpack" in s:
        return 230
    return LIGHT


def render(now, weather, cal_events, muell_events, errors):
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    today = now.date()

    # ------------------------------------------------ Kopfbereich
    # Links oben: Wochentag groß, darunter das Datum (feste Höhe wie früher die Uhr)
    big = font(170, bold=True)
    bb = big.getbbox("0123456789:")
    clock_h = bb[3] - bb[1] + 12
    clock_y = 26
    kw = now.isocalendar()[1]

    # rechte Spalte: Akku, Ort, Aktualisiert
    sm = font(38, bold=True)
    sm_digit_w = max(int(round(text_w(d, str(i), sm))) for i in range(10)) + 2
    sm_pct_w = int(round(text_w(d, "%", sm))) + 4
    sbb = sm.getbbox("0123456789%")
    sm_h = sbb[3] - sbb[1] + 8
    bat_text_w = 3 * sm_digit_w + sm_pct_w + sm_digit_w    # Platz für "100%" + Löschfeld
    bat_icon_x = W - M - bat_text_w - 84
    bat_y = 44
    draw_battery_icon(d, bat_icon_x, bat_y + 4)
    bat_x = bat_icon_x + 84

    wt = WOCHENTAGE[now.weekday()]
    max_w = bat_icon_x - M - 30
    size = 120
    while size > 60 and text_w(d, wt, font(size, bold=True)) > max_w:
        size -= 4
    fw = font(size, bold=True)
    wbb = fw.getbbox(wt)
    d.text((M - 2, clock_y + clock_h - wbb[3] - 4), wt, font=fw, fill=BLACK)
    datum = f"{now.day}. {MONATE[now.month - 1]} {now.year}"
    d.text((M, clock_y + clock_h + 8), datum, font=font(44, bold=True), fill=BLACK)

    rx = W - M
    def right(txt, y, f, fill=BLACK):
        d.text((rx - text_w(d, txt, f), y), txt, font=f, fill=fill)
    right(f"{ORT_NAME} · KW {kw}", 112, font(32))
    right(f"Aktualisiert {now:%H:%M}", 156, font(32))
    if errors:
        right("⚠ " + fit(d, ", ".join(sorted(set(errors))), font(24), 420), 200, font(24))

    y = clock_y + clock_h + 70
    d.line((M, y, W - M, y), fill=BLACK, width=3)

    # ------------------------------------------------ Wetter
    y += 18
    if weather:
        try:
            cur = weather["current"]
            daily = weather["daily"]
            hourly = weather["hourly"]
            code = int(cur["weather_code"])
            isday = bool(cur.get("is_day", 1))
            weather_icon(d, wmo_kind(code), M, y, 180, isday)
            temp = f"{round(cur['temperature_2m'])}°"
            d.text((M + 210, y - 10), temp, font=font(150, bold=True), fill=BLACK)
            tw = text_w(d, temp, font(150, bold=True))
            d.text((M + 214, y + 146), fit(d, WMO_TEXT.get(code, ""), font(34), 340), font=font(34), fill=BLACK)
            d.text((M + 214, y + 186), f"gefühlt {round(cur['apparent_temperature'])}°", font=font(30), fill=DARK)

            # Heute-Box rechts
            bx = max(M + 230 + tw + 30, 600)
            lines = [
                (f"{round(daily['temperature_2m_max'][0])}° / {round(daily['temperature_2m_min'][0])}°", font(44, bold=True)),
                (f"Regen {daily['precipitation_probability_max'][0] or 0} %  ·  {daily['precipitation_sum'][0]:.1f} mm".replace(".", ","), font(32)),
                (f"Wind {round(cur['wind_speed_10m'])} km/h", font(32)),
                (f"Sonne {daily['sunrise'][0][-5:]} – {daily['sunset'][0][-5:]}", font(32)),
            ]
            yy = y - 2
            for txt, f in lines:
                d.text((bx, yy), fit(d, txt, f, W - M - bx), font=f, fill=BLACK)
                yy += 44 if f.size < 40 else 56
            y += 230

            # Stundenverlauf: 6 Spalten alle 3 h
            times = [dt.datetime.fromisoformat(t).replace(tzinfo=TZ) for t in hourly["time"]]
            idx0 = next((i for i, t in enumerate(times) if t > now), 0)
            cols = [i for i in range(idx0, len(times), 3)][:6]
            cw = (W - 2 * M) / 6
            d.line((M, y, W - M, y), fill=LIGHT, width=2)
            y += 10
            for c, i in enumerate(cols):
                cx = M + c * cw
                lab = f"{times[i]:%H} Uhr"
                f = font(28)
                d.text((cx + (cw - text_w(d, lab, f)) / 2, y), lab, font=f, fill=DARK)
                isz = 66
                weather_icon(d, wmo_kind(int(hourly["weather_code"][i])), cx + (cw - isz) / 2, y + 36, isz,
                             bool(hourly["is_day"][i]))
                t = f"{round(hourly['temperature_2m'][i])}°"
                f = font(34, bold=True)
                if hourly["precipitation_probability"][i]:
                    t += f"  {hourly['precipitation_probability'][i]}%"
                    f2 = font(26)
                    t1 = f"{round(hourly['temperature_2m'][i])}°"
                    tot = text_w(d, t1, f) + 10 + text_w(d, t[len(t1):].strip(), f2)
                    x0 = cx + (cw - tot) / 2
                    ty = 106
                    d.text((x0, y + ty), t1, font=f, fill=BLACK)
                    d.text((x0 + text_w(d, t1, f) + 10, y + ty + 7), t[len(t1):].strip(), font=f2, fill=DARK)
                else:
                    d.text((cx + (cw - text_w(d, t, f)) / 2, y + 106), t, font=f, fill=BLACK)
            y += 160

            # Tage: nächste 5 Tage
            d.line((M, y, W - M, y), fill=LIGHT, width=2)
            y += 10
            cw = (W - 2 * M) / 5
            for c in range(5):
                k = c + 1
                if k >= len(daily["time"]):
                    break
                day = dt.date.fromisoformat(daily["time"][k])
                cx = M + c * cw
                lab = WT_KURZ[day.weekday()] if k > 1 else "Morgen"
                f = font(32, bold=True)
                d.text((cx + (cw - text_w(d, lab, f)) / 2, y), lab, font=f, fill=BLACK)
                isz = 72
                weather_icon(d, wmo_kind(int(daily["weather_code"][k])), cx + (cw - isz) / 2, y + 40, isz)
                t = f"{round(daily['temperature_2m_max'][k])}° / {round(daily['temperature_2m_min'][k])}°"
                f = font(32)
                ty = 116
                d.text((cx + (cw - text_w(d, t, f)) / 2, y + ty), t, font=f, fill=BLACK)
                p = daily["precipitation_probability_max"][k]
                if p:
                    t = f"{p} %"
                    f = font(26)
                    d.text((cx + (cw - text_w(d, t, f)) / 2, y + ty + 38), t, font=f, fill=DARK)
            y += 192
        except Exception:
            traceback.print_exc()
            errors.append("Wetterdaten")
            d.text((M, y), "Wetterdaten fehlerhaft", font=font(40), fill=BLACK)
            y += 80
    else:
        d.text((M, y), "Wetter nicht verfügbar", font=font(40), fill=BLACK)
        y += 80

    d.line((M, y, W - M, y), fill=BLACK, width=3)

    # ------------------------------------------------ Müll (unten, feste Höhe)
    muell_top = H - M - 184
    # ------------------------------------------------ Termine (dazwischen)
    y += 14
    d.text((M, y), "Termine", font=font(40, bold=True), fill=BLACK)
    y += 58
    row_h = 52
    upcoming = sorted([e for e in cal_events if e["end"] > now and e["start"].date() <= today + dt.timedelta(days=TERMIN_TAGE)],
                      key=lambda e: (e["start"].date(), not e["allday"], e["start"]))
    max_rows = int((muell_top - 10 - y) // row_h)
    col_day, col_time = M, M + 220
    col_title = M + 372
    last_day = None
    shown = 0
    for e in upcoming:
        if shown >= max_rows:
            break
        sday = max(e["start"].date(), today)
        is_new = sday != last_day
        if is_new and shown and shown + 1 > max_rows:
            break
        if is_new:
            if shown:
                d.line((M, y - 6, W - M, y - 6), fill=LIGHT, width=1)
            lab = day_label(sday, today)
            if lab in ("Heute", "Morgen"):
                f = font(34, bold=True)
                bw = text_w(d, lab, f) + 20
                d.rectangle((col_day - 4, y - 2, col_day - 4 + bw, y + 44), fill=BLACK)
                d.text((col_day + 6, y + 1), lab, font=f, fill=WHITE)
            else:
                d.text((col_day, y + 1), lab, font=font(34, bold=True), fill=BLACK)
            last_day = sday
        if e["allday"]:
            tlab = "ganztägig"
            ft = font(26)
            d.text((col_time, y + 6), tlab, font=ft, fill=DARK)
        elif e["start"].date() < today:
            d.text((col_time, y + 6), f"bis {e['end']:%H:%M}", font=font(28), fill=DARK)
        else:
            d.text((col_time, y + 1), f"{e['start']:%H:%M}", font=font(34), fill=BLACK)
        f = font(34)
        d.text((col_title, y + 1), fit(d, e["summary"], f, W - M - col_title), font=f, fill=BLACK)
        y += row_h
        shown += 1
    if not upcoming:
        d.text((M, y), f"Keine Termine in den nächsten {TERMIN_TAGE} Tagen", font=font(34), fill=DARK)
    elif shown < len(upcoming):
        rest = len(upcoming) - shown
        d.text((col_title, y - 4), f"+ {rest} weitere", font=font(26), fill=DARK)

    # ------------------------------------------------ Müllabfuhr
    y = muell_top
    d.line((M, y, W - M, y), fill=BLACK, width=3)
    y += 14
    d.text((M, y), "Müllabfuhr", font=font(40, bold=True), fill=BLACK)
    y += 58
    nxt = {}
    for e in sorted(muell_events, key=lambda e: e["start"]):
        if e["start"].date() < today:
            continue
        key = re.sub(r"\s+", " ", e["summary"].strip())
        if key not in nxt:
            nxt[key] = e["start"].date()
    items = sorted(nxt.items(), key=lambda kv: kv[1])[:4]
    if not items:
        d.text((M, y), "Keine Abfuhrtermine gefunden", font=font(32), fill=DARK)
    cw = (W - 2 * M) / 2
    for i, (name, day) in enumerate(items):
        cx = M + (i % 2) * cw
        cy = y + (i // 2) * 60
        draw_bin(d, cx, cy, 48, muell_gray(name))
        delta = (day - today).days
        when = day_label(day, today)
        if delta >= 2:
            when = f"{WT_KURZ[day.weekday()]} {day.day:02d}.{day.month:02d}."
        fb = font(32, bold=True)
        fn = font(30)
        wx = cx + 62
        if delta in (0, 1):
            bw = text_w(d, when.upper(), fb) + 16
            d.rectangle((wx - 6, cy + 2, wx - 6 + bw, cy + 46), fill=BLACK)
            d.text((wx + 2, cy + 6), when.upper(), font=fb, fill=WHITE)
            wx += bw + 6
        else:
            d.text((wx, cy + 6), when, font=fb, fill=BLACK)
            wx += text_w(d, when, fb) + 14
        d.text((wx, cy + 8), fit(d, name, fn, cx + cw - 16 - wx), font=fn, fill=BLACK)

    layout = {"BAT_X": bat_x, "BAT_Y": bat_y, "SM_W": sm_digit_w, "PCT_W": sm_pct_w}
    sprites = make_sprites(sm, sm_digit_w, sm_pct_w, sm_h)
    return img, layout, sprites


def make_sprites(sm, sm_w, pct_w, sm_h):
    """Ziffernbilder für den Akkustand, den der Kindle selbst einzeichnet."""
    sprites = {}
    yoff = sm.getbbox("0123456789%")[1] - 4

    def mk(ch, w):
        im = Image.new("L", (int(w), int(sm_h)), WHITE)
        dd = ImageDraw.Draw(im)
        if ch.strip():
            tw = dd.textlength(ch, font=sm)
            dd.text(((w - tw) / 2, -yoff), ch, font=sm, fill=BLACK)
        return im

    for i in range(10):
        sprites[f"sm_{i}.png"] = mk(str(i), sm_w)
    sprites["sm_pct.png"] = mk("%", pct_w)
    sprites["sm_blank.png"] = mk(" ", sm_w)
    return sprites


def preview(img, layout, sprites, battery=87):
    """Vorschau mit eingezeichnetem Akkustand – so sieht es auf dem Kindle aus."""
    p = img.copy()
    x, y = layout["BAT_X"], layout["BAT_Y"]
    for ch in f"{battery}%":
        s = sprites["sm_pct.png" if ch == "%" else f"sm_{ch}.png"]
        p.paste(s, (x, y))
        x += s.width
    return p


# ---------------------------------------------------------------- Hauptprogramm
def main():
    now = dt.datetime.now(TZ)
    if os.environ.get("TEST_NOW"):
        now = dt.datetime.fromisoformat(os.environ["TEST_NOW"]).replace(tzinfo=TZ)
    errors = []

    weather = None
    try:
        weather = get_weather()
        print(f"Wetter von {WETTER_QUELLE}")
    except Exception as ex:
        print(f"Wetter nicht abrufbar: {ex}", file=sys.stderr)
        errors.append("Wetter")

    win_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    win_end = win_start + dt.timedelta(days=max(TERMIN_TAGE, 45))

    cal_urls = [u for u in re.split(r"\s+", os.environ.get("CALENDAR_URLS", "")) if u]
    events = load_calendar_events(cal_urls, win_start, win_end, errors)

    muell_urls = [u for u in re.split(r"\s+", os.environ.get("MUELL_ICS_URL", "")) if u]
    local_muell = os.path.join(SCRIPT_DIR, "muell.ics")
    if os.path.exists(local_muell):
        muell_urls.append(local_muell)
    muell = load_calendar_events(muell_urls, win_start, win_end, errors)

    # Müll-Termine aus dem normalen Kalender ebenfalls in den Müll-Bereich verschieben
    muell += [e for e in events if is_muell(e["summary"])]
    events = [e for e in events if not is_muell(e["summary"])]

    img, layout, sprites = render(now, weather, events, muell, errors)

    out = os.environ.get("OUTPUT_DIR", os.path.join(SCRIPT_DIR, "public"))
    token = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("DASH_TOKEN", "")) or "dash"
    target = os.path.join(out, token)
    os.makedirs(target, exist_ok=True)
    img.save(os.path.join(target, "dash.png"), optimize=True)
    for name, im in sprites.items():
        im.save(os.path.join(target, name), optimize=True)
    with open(os.path.join(target, "layout.conf"), "w") as fh:
        for k, v in layout.items():
            fh.write(f"{k}={int(v)}\n")
    preview(img, layout, sprites).save(os.path.join(target, "vorschau.png"), optimize=True)
    with open(os.path.join(out, ".nojekyll"), "w"):
        pass
    with open(os.path.join(out, "index.html"), "w") as fh:
        fh.write("<!doctype html><title>OK</title>OK\n")
    # Pfad bewusst nicht ausgeben: Protokolle öffentlicher Repositories kann jeder lesen
    print(f"Fertig: Bild erzeugt ({now:%d.%m.%Y %H:%M}), Probleme: {errors or 'keine'}")


if __name__ == "__main__":
    sys.exit(main())
