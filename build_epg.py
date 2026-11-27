#!/usr/bin/env python3
"""
Lädt freie XMLTV-Programmdaten, behält nur die Sender aus channels.json
und schreibt pro Sendetag (05:00 bis 05:00 Uhr) eine kompakte JSON-Datei.

Aufruf: python3 build_epg.py --out site
Optional: --source <Datei oder URL> (Standard: epg-de auf GitHub)
"""
import argparse, gzip, io, json, os, re, sys, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SOURCE = "https://raw.githubusercontent.com/Kaimandura/epg-de/main/epg/de.xml.gz"
TZ = ZoneInfo("Europe/Berlin")
DAY_START_HOUR = 5
DAYS_BACK, DAYS_AHEAD = 1, 7


def load(source):
    if re.match(r"https?://", source):
        req = urllib.request.Request(source, headers={"User-Agent": "tv-programm-app"})
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
    else:
        with open(source, "rb") as f:
            raw = f.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return io.BytesIO(raw)


def ts(s):
    return datetime.strptime(s.strip(), "%Y%m%d%H%M%S %z")


def text(el, tag):
    x = el.find(tag)
    return (x.text or "").strip() if x is not None and x.text else ""


def pick_image(el):
    urls = [x.get("src", "") for x in el.findall("icon")] + [(x.text or "").strip() for x in el.findall("image")]
    urls = [u for u in urls if u]
    if not urls:
        return ""
    best = next((u for u in urls if u.startswith("https://") and "16-9" in u), None) \
        or next((u for u in urls if u.startswith("https://")), None) or urls[0]
    return best.replace("http://", "https://", 1)


def pick_desc(el):
    descs = [(x.text or "").strip() for x in el.findall("desc") if x.text]
    if not descs:
        return ""
    complete = [d for d in descs if not d.rstrip().endswith("...")]
    return max(complete or descs, key=len)


def episode(el):
    for x in el.findall("episode-num"):
        if x.get("system") == "onscreen" and x.text:
            m = re.fullmatch(r"S(\d+)E(\d+)", x.text.strip())
            if m:
                return f"Staffel {int(m.group(1))}, Folge {int(m.group(2))}"
            return x.text.strip()
    return ""


def parse_programme(el, year_now):
    p = {"s": int(ts(el.get("start")).timestamp())}
    stop = el.get("stop")
    if stop:
        p["e"] = int(ts(stop).timestamp())
    p["t"] = text(el, "title")
    st = text(el, "sub-title")
    if st and not re.match(r"vom \d", st):
        p["st"] = st
    d = pick_desc(el)
    for prefix in (p["t"], st):
        if prefix and d.startswith(prefix + " - "):
            d = d[len(prefix) + 3:]
    if d:
        p["desc"] = d
    cats = [(x.text or "").strip() for x in el.findall("category") if x.text]
    if cats:
        p["g"] = cats[0]
    date = text(el, "date")
    if date[:4].isdigit():
        y = int(date[:4])
        if y < year_now or any("film" in c.lower() for c in cats):
            p["j"] = str(y)
    country = text(el, "country")
    if country:
        p["l"] = country.replace(",", "/")
    credits = el.find("credits")
    if credits is not None:
        directors = [x.text.strip() for x in credits.findall("director") if x.text]
        actors = [x.text.strip() for x in credits.findall("actor") if x.text]
        hosts = [x.text.strip() for x in credits.findall("presenter") if x.text]
        if directors: p["r"] = ", ".join(directors[:2])
        if actors: p["a"] = ", ".join(actors[:5])
        if hosts: p["mod"] = ", ".join(hosts[:2])
    for r in el.findall("rating"):
        v = text(r, "value")
        if r.get("system", "").startswith("telekom") and v.isdigit():
            p["fsk"] = v
    ep = episode(el)
    if ep:
        p["f"] = ep
    img = pick_image(el)
    if img:
        p["img"] = img
    return p


def broadcast_day(dt):
    return (dt.astimezone(TZ) - timedelta(hours=DAY_START_HOUR)).date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--source", default=SOURCE)
    ap.add_argument("--channels", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "channels.json"))
    args = ap.parse_args()

    channels = json.load(open(args.channels, encoding="utf-8"))
    by_xmltv = {c["xmltv"]: c["id"] for c in channels}
    now = datetime.now(timezone.utc)
    today = broadcast_day(now)
    wanted_days = {today + timedelta(days=i) for i in range(-DAYS_BACK, DAYS_AHEAD + 1)}

    progs = {c["id"]: [] for c in channels}
    for _, el in ET.iterparse(load(args.source), events=("end",)):
        if el.tag == "programme":
            cid = by_xmltv.get(el.get("channel"))
            if cid:
                try:
                    progs[cid].append(parse_programme(el, now.astimezone(TZ).year))
                except Exception as exc:
                    print("Übersprungen:", exc, file=sys.stderr)
            el.clear()
        elif el.tag == "channel":
            el.clear()

    days = {d: {c["id"]: [] for c in channels} for d in wanted_days}
    for cid, items in progs.items():
        items.sort(key=lambda p: p["s"])
        uniq = []
        for p in items:
            if uniq and p["s"] == uniq[-1]["s"]:
                continue
            uniq.append(p)
        for i, p in enumerate(uniq):
            if "e" not in p or p["e"] <= p["s"]:
                p["e"] = uniq[i + 1]["s"] if i + 1 < len(uniq) else p["s"] + 3600
            first = broadcast_day(datetime.fromtimestamp(p["s"], timezone.utc))
            last = broadcast_day(datetime.fromtimestamp(p["e"] - 1, timezone.utc))
            d = first
            while d <= last:
                if d in days:
                    days[d][cid].append(p)
                d += timedelta(days=1)

    out = os.path.join(args.out, "data")
    os.makedirs(out, exist_ok=True)
    updated = now.isoformat(timespec="minutes")
    written = []
    for d in sorted(days):
        total = sum(len(v) for v in days[d].values())
        if not total:
            continue
        path = os.path.join(out, f"{d.isoformat()}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"day": d.isoformat(), "updated": updated, "channels": days[d]}, f, ensure_ascii=False, separators=(",", ":"))
        written.append(d.isoformat())
        print(f"{d}: {total} Sendungen, {os.path.getsize(path)//1024} KB")
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": updated, "days": written}, f)
    missing = [c["name"] for c in channels if not progs[c["id"]]]
    if missing:
        print("Achtung, keine Daten für:", ", ".join(missing), file=sys.stderr)
    if not written:
        sys.exit("Keine Programmdaten gefunden – Quelle prüfen.")


if __name__ == "__main__":
    main()
