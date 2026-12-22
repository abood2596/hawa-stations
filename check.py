#!/usr/bin/env python3
"""Checks every link in stations.json and writes the list the app reads.

stations.json            edited by hand: the stations and their links, best first
published/stations.json  what the app downloads; only ever written here, from a valid stations.json
published/health.json    what the last checks found

A link that fails is never removed: some broadcasters refuse this server at times and still work for
listeners. After DEMOTE_AFTER failed days in a row it only moves behind the station's working links,
and it gets its place back on the first good check.
"""
import json, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEMOTE_AFTER = 3
TRIES, PAUSE = 3, 20
UA = {"User-Agent": "Hawa-link-check/1.0"}


def get(url, limit, seconds=20):
    """Up to `limit` bytes of url. Returns (final url, content type, data)."""
    end = time.monotonic() + seconds
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15) as r:
        data = b""
        while len(data) < limit and time.monotonic() < end:
            chunk = r.read1(min(16384, limit - len(data)))
            if not chunk:
                break
            data += chunk
        return r.geturl(), r.headers.get_content_type(), data


def probe(url, depth=0):
    """Fetches real audio from the link; raises when there is none."""
    final, kind, data = get(url, 64 * 1024)
    if not data.lstrip().startswith(b"#EXTM3U"):
        if depth == 0 and not (kind.startswith(("audio/", "video/")) or kind in ("application/ogg", "application/octet-stream")):
            raise ValueError(f"not audio: {kind}")
        if len(data) < 2048:
            raise ValueError(f"only {len(data)} bytes")
        return
    if depth > 2:
        raise ValueError("playlist loop")
    lines = [l.strip() for l in data.decode("utf-8", "replace").splitlines() if l.strip()]
    entries = [l for l in lines if not l.startswith("#")]
    if any(l.startswith("#EXT-X-STREAM-INF") for l in lines):
        nxt = entries[0]
    elif entries:
        nxt = entries[-1]
    else:
        raise ValueError("empty playlist")
    probe(urllib.parse.urljoin(final, nxt), depth + 1)


def reason(e):
    code = getattr(e, "code", None)
    return f"HTTP {code}" if code else re.sub(r"https?://\S+", "", f"{type(e).__name__}: {e}")[:120]


def check(url):
    """None when the link works, otherwise why not."""
    why = None
    for i in range(TRIES):
        if i:
            time.sleep(PAUSE)
        try:
            probe(url)
            return None
        except Exception as e:
            why = reason(e)
    return why


def validate(src):
    errors = []
    stations = src.get("stations")
    if not isinstance(stations, list) or not stations:
        return ["no stations"]
    seen = set()
    for s in stations:
        sid = s.get("id", "")
        if not re.fullmatch(r"hawa-pinned-[a-z0-9-]+", sid) or sid in seen:
            errors.append(f"bad or repeated id: {sid!r}")
        seen.add(sid)
        if not str(s.get("name", "")).strip():
            errors.append(f"{sid}: no name")
        if not s.get("links"):
            errors.append(f"{sid}: no links")
    groups = [(s.get("id"), s.get("links") or []) for s in stations] + list((src.get("links") or {}).items())
    for sid, links in groups:
        for l in links:
            if not isinstance(l, str) or not re.fullmatch(r"https://[^\s]+", l):
                errors.append(f"{sid}: link must start with https:// and have no spaces: {l!r}")
    return errors


def load(path, default):
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def save(path, data):
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")


def run(check=check, now=None):
    now = now or datetime.now(timezone.utc)
    stamp, today = now.strftime("%Y-%m-%dT%H:%M:%SZ"), now.strftime("%Y-%m-%d")
    src = json.loads((ROOT / "stations.json").read_text("utf-8"))
    errors = validate(src)
    if errors:
        print("stations.json was NOT published:\n- " + "\n- ".join(errors))
        return 1

    old = load(ROOT / "published/health.json", {}).get("links", {})
    groups = [(s["name"], s["links"]) for s in src["stations"]] + list((src.get("links") or {}).items())
    health = {}
    for url in dict.fromkeys(u for _, links in groups for u in links):
        h = dict(old.get(url, {"failedDays": 0, "lastOk": None}))
        why = check(url)
        if why is None:
            h = {"ok": True, "failedDays": 0, "lastOk": stamp}
        else:
            # Several runs on one day count as one failed day.
            days = h["failedDays"] + (h.get("lastFailedDay") != today)
            h = {"ok": False, "failedDays": days, "lastOk": h.get("lastOk"), "lastFailedDay": today, "why": why}
        health[url] = h
        print("ok  " if h["ok"] else "FAIL", urllib.parse.urlsplit(url).netloc, h.get("why", ""), f"days={h['failedDays']}")

    def order(links):
        return sorted(dict.fromkeys(links), key=lambda u: health[u]["failedDays"] >= DEMOTE_AFTER)

    out = {
        "format": 1,
        "stations": [{**s, "links": order(s["links"])} for s in src["stations"]],
        "links": {k: order(v) for k, v in (src.get("links") or {}).items() if v},
    }
    before = load(ROOT / "published/stations.json", {})
    if {k: v for k, v in before.items() if k != "updated"} != out:
        save(ROOT / "published/stations.json", {"format": 1, "updated": stamp, **{k: out[k] for k in ("stations", "links")}})
        print("published a new list")
    save(ROOT / "published/health.json", {"checked": stamp, "links": health})

    # What a person has to look at: the text of the alert, or no file when all is well.
    alert = []
    for name, links in groups:
        bad = [u for u in links if not health[u]["ok"]]
        if links and len(bad) == len(links):
            alert.append(f"### {name}: ولا رابط اشتغل بفحص اليوم\nلازم رابط جديد إذا المحطة ساكتة بالتطبيق كمان.")
        elif any(health[u]["failedDays"] >= DEMOTE_AFTER for u in bad):
            alert.append(f"### {name}: في رابط واقف من {DEMOTE_AFTER} أيام أو أكثر\nالمحطة شغالة على رابط تاني، والواقف نزل لآخر القائمة.")
        else:
            continue
        alert += [f"- `{u}`: {health[u]['why']}" for u in bad]
    path = ROOT / "alert.md"
    path.unlink(missing_ok=True)
    if alert:
        path.write_text("\n".join(alert) + "\n\nالروابط بتتعدّل بملف `stations.json`، والتطبيق بياخدها لحاله.\n", "utf-8")
        print(path.read_text("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(run())
