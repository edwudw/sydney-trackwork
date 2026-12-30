#!/usr/bin/env python3
"""
Daily updater for trackwork.edwardwebb.org

Fetches Transport for NSW GTFS-Realtime Alerts v2 for Sydney Trains, NSW Trains,
and Sydney Metro, filters planned maintenance / trackwork alerts, and writes a
rolling 32-day horizon to data/trackwork.json atomically.

Usage:
  export TFNSW_API_KEY="your-key-from-opendata.transport.nsw.gov.au"
  python3 scripts/update_trackwork.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from google.transit import gtfs_realtime_pb2

SYDNEY_TZ = ZoneInfo("Australia/Sydney")
API_BASE = "https://api.transport.nsw.gov.au/v2/gtfs/alerts"
FEEDS = [
    ("sydneytrains", "https://transportnsw.info/alerts"),
    ("nswtrains", "https://transportnsw.info/alerts"),
    ("metro", "https://transportnsw.info/alerts"),
]

# Known hubs matching the frontend STATIONS dictionary for automatic corridor highlighting
KNOWN_STATIONS = [
    "Newcastle Interchange", "Bondi Junction", "Circular Quay", "North Strathfield",
    "North Wollongong", "Victoria Cross", "Milsons Point", "Regents Park",
    "North Sydney", "Olympic Park", "Campbelltown", "Port Kembla",
    "Emu Plains", "Wolli Creek", "Bomaderry", "Crows Nest", "Town Hall",
    "Strathfield", "Parramatta", "Hurstville", "Sutherland", "Liverpool",
    "Cabramatta", "Leppington", "Bankstown", "Blacktown", "Schofields",
    "Chatswood", "Macarthur", "Sydenham", "Granville", "Lidcombe",
    "Ashfield", "Waterfall", "Cronulla", "Wollongong", "Katoomba",
    "Richmond", "Tallawong", "Redfern", "Wynyard", "St James",
    "Central", "Museum", "Gordon", "Hornsby", "Berowra", "Gosford",
    "Epping", "Penrith", "Dapto", "Revesby",
]

LINE_PATTERNS = {
    "T1": re.compile(r"\bT1\b|North Shore|Western Line", re.I),
    "T2": re.compile(r"\bT2\b|Leppington", re.I),
    "T3": re.compile(r"\bT3\b|Liverpool\s*&\s*Inner West", re.I),
    "T4": re.compile(r"\bT4\b|Eastern Suburbs|Illawarra", re.I),
    "T5": re.compile(r"\bT5\b|Cumberland", re.I),
    "T6": re.compile(r"\bT6\b|Lidcombe\s*&\s*Bankstown", re.I),
    "T7": re.compile(r"\bT7\b|Olympic Park", re.I),
    "T8": re.compile(r"\bT8\b|Airport\s*&\s*South", re.I),
    "T9": re.compile(r"\bT9\b|Northern Line", re.I),
    "M1": re.compile(r"\bM1\b|Sydney Metro|Metro North West", re.I),
    "CCN": re.compile(r"\bCCN\b|Central Coast\s*&\s*Newcastle", re.I),
    "SCO": re.compile(r"\bSCO\b|South Coast Line", re.I),
    "BMT": re.compile(r"\bBMT\b|Blue Mountains Line", re.I),
}


def pick_text(translated) -> str:
    if not translated or not translated.translation:
        return ""
    for item in translated.translation:
        if item.language.startswith("en") or not item.language:
            return item.text.strip()
    return translated.translation[0].text.strip()


def detect_lines(text: str, route_ids: list[str]) -> list[str]:
    found: list[str] = []
    hay = f"{text} {' '.join(route_ids)}"
    for code, pat in LINE_PATTERNS.items():
        if pat.search(hay) and code not in found:
            found.append(code)
    return found or ["T1"]


def detect_segments(text: str) -> list[list[str]]:
    found_with_pos = []
    low = text.lower()
    for st in KNOWN_STATIONS:
        idx = low.find(st.lower())
        if idx != -1:
            found_with_pos.append((idx, st))
    found_with_pos.sort(key=lambda x: x[0])
    ordered = []
    for _, st in found_with_pos:
        if st not in ordered:
            ordered.append(st)
    if len(ordered) >= 2:
        return [ordered]
    return []


def detect_severity(effect: int, text: str) -> str:
    low = text.lower()
    if "buses replace" in low or "bus replace" in low or "no trains run" in low or "closed" in low:
        return "replacement_bus"
    if "timetable change" in low or "permanent" in low:
        return "timetable_update"
    if effect in (gtfs_realtime_pb2.Alert.NO_SERVICE, gtfs_realtime_pb2.Alert.DETOUR):
        return "replacement_bus"
    return "changed_timetable"


def fetch_feed(api_key: str, feed_name: str) -> gtfs_realtime_pb2.FeedMessage:
    url = f"{API_BASE}/{feed_name}"
    headers = {"Authorization": f"apikey {api_key}"}
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(resp.content)
    return feed


def main() -> int:
    api_key = os.environ.get("TFNSW_API_KEY", "").strip()
    if not api_key:
        print("ERROR: TFNSW_API_KEY environment variable is not set.", file=sys.stderr)
        print("Get a free key at https://opendata.transport.nsw.gov.au/", file=sys.stderr)
        return 1

    now = dt.datetime.now(SYDNEY_TZ)
    today = now.date()
    horizon_days = 32
    end_horizon = today + dt.timedelta(days=horizon_days - 1)

    alerts = []
    seen_ids = set()

    for feed_name, default_url in FEEDS:
        try:
            feed = fetch_feed(api_key, feed_name)
        except Exception as exc:
            print(f"WARN: Failed to fetch {feed_name}: {exc}", file=sys.stderr)
            continue

        for entity in feed.entity:
            if not entity.HasField("alert"):
                continue
            al = entity.alert
            header = pick_text(al.header_text)
            desc = pick_text(al.description_text)
            full_text = f"{header}\n{desc}"

            # Keep maintenance / planned trackwork alerts
            is_maint = (al.cause == gtfs_realtime_pb2.Alert.MAINTENANCE) or bool(
                re.search(r"\btrackwork\b|\bplanned work\b|\bbuses replace\b", full_text, re.I)
            )
            if not is_maint:
                continue

            if not al.active_period:
                continue

            route_ids = [ie.route_id for ie in al.informed_entity if ie.route_id]
            lines = detect_lines(full_text, route_ids)
            severity = detect_severity(al.effect, full_text)
            segments = detect_segments(full_text)
            url = pick_text(al.url) or default_url

            for p_idx, period in enumerate(al.active_period):
                start_ts = period.start if period.start else int(now.timestamp())
                end_ts = period.end if period.end else start_ts
                start_d = dt.datetime.fromtimestamp(start_ts, SYDNEY_TZ).date()
                end_d = dt.datetime.fromtimestamp(end_ts, SYDNEY_TZ).date()

                if end_d < today or start_d > end_horizon:
                    continue

                aid = f"{feed_name}-{entity.id}-{p_idx}"
                if aid in seen_ids:
                    continue
                seen_ids.add(aid)

                alerts.append({
                    "id": aid,
                    "start": max(start_d, today).isoformat(),
                    "end": min(end_d, end_horizon).isoformat(),
                    "lines": lines,
                    "severity": severity,
                    "title": header or "Planned trackwork",
                    "summary": re.sub(r"\s+", " ", desc)[:400],
                    "time_window": f"{start_d.strftime('%a %-d %b')} – {end_d.strftime('%a %-d %b %Y')}",
                    "alternative": "Check Trip Planner or station announcements for replacement services.",
                    "segments": segments,
                    "source_url": url,
                })

    alerts.sort(key=lambda a: (a["start"], a["severity"], a["title"]))

    # TfNSW typically publishes detailed planned trackwork ~14 days ahead
    published_through = max(
        [a["end"] for a in alerts] + [(today + dt.timedelta(days=14)).isoformat()]
    )

    payload = {
        "meta": {
            "site": "trackwork.edwardwebb.org",
            "updated_at": now.isoformat(timespec="seconds"),
            "published_through": min(published_through, end_horizon.isoformat()),
            "start_date": today.isoformat(),
            "days": horizon_days,
            "source_note": "Auto-updated daily from Transport for NSW GTFS-Realtime Alerts v2.",
        },
        "alerts": alerts,
    }

    out_path = Path(__file__).resolve().parent.parent / "data" / "trackwork.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=out_path.parent, delete=False, encoding="utf-8") as tmp:
        json.dump(payload, tmp, indent=2, ensure_ascii=False)
        tmp_name = tmp.name
    os.replace(tmp_name, out_path)
    print(f"OK: Wrote {len(alerts)} alerts to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
