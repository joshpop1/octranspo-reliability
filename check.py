"""Quick health check: run  python check.py  to see if data is coming in.

OC Transpo's feed gives predicted arrival TIMES, not "minutes late", so this script
works out the delay itself: predicted arrival minus scheduled arrival (from the static schedule zip).
"""
import csv
import io
import sqlite3
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Toronto")
db = sqlite3.connect("data/octranspo.db")
now = int(time.time())

# ---------- basic counts ----------
for table in ["trip_updates", "vehicle_positions"]:
    count, last = db.execute(f"SELECT COUNT(*), MAX(poll_ts) FROM {table}").fetchone()
    age = f"{(now - last) // 60} min ago" if last else "never"
    print(f"{table}: {count:,} rows, last saved {age}")

cancelled = db.execute(
    "SELECT COUNT(DISTINCT trip_id) FROM trip_updates WHERE trip_status = 3"
).fetchone()[0]
print(f"cancelled trips seen so far: {cancelled}")

# ---------- delays from the latest poll ----------
latest = db.execute(
    """SELECT trip_id, route_id, next_stop_id, next_stop_seq, next_arrival_time
       FROM trip_updates
       WHERE poll_ts = (SELECT MAX(poll_ts) FROM trip_updates)
         AND next_arrival_time IS NOT NULL AND next_arrival_time > 0
         AND trip_status != 3"""
).fetchall()

zips = sorted(Path("data/gtfs_static").glob("GTFSExport_*.zip"))
if not latest or not zips:
    print("\n(no arrival times or no schedule zip yet, skipping delay check)")
    raise SystemExit

print(f"\nreading schedule from {zips[-1].name} (takes a few seconds)...")
wanted = {r[0] for r in latest}
by_seq, by_stop = {}, {}  # (trip_id, stop_sequence) -> "HH:MM:SS", (trip_id, stop_id) -> "HH:MM:SS"
with zipfile.ZipFile(zips[-1]) as z, z.open("stop_times.txt") as f:
    for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")):
        if row["trip_id"] in wanted:
            t = row["arrival_time"] or row["departure_time"]
            by_seq[(row["trip_id"], row["stop_sequence"])] = t
            by_stop[(row["trip_id"], row["stop_id"])] = t


def scheduled_epoch(hms, predicted):
    """GTFS times are 'seconds after the service day started' and can go past 24:00.
    Try today's and yesterday's service day, keep whichever is closest to the prediction."""
    h, m, s = (int(x) for x in hms.split(":"))
    secs = h * 3600 + m * 60 + s
    today = datetime.fromtimestamp(predicted, TZ).date()
    best = None
    for d in (today, today - timedelta(days=1)):
        midnight = datetime(d.year, d.month, d.day, tzinfo=TZ)
        cand = int(midnight.timestamp()) + secs
        if best is None or abs(cand - predicted) < abs(best - predicted):
            best = cand
    return best


delays = {}  # route -> list of minutes late
matched = 0
for trip_id, route, stop_id, seq, predicted in latest:
    sched = None
    if seq:
        sched = by_seq.get((trip_id, str(seq)))
    if sched is None and stop_id:
        sched = by_stop.get((trip_id, stop_id))
    if not sched:
        continue
    matched += 1
    delays.setdefault(route, []).append((predicted - scheduled_epoch(sched, predicted)) / 60)

print(f"matched {matched} of {len(latest)} live trips to the schedule")
if not delays:
    print("couldn't match any trips: the schedule zip might be out of date, run collector overnight")
    raise SystemExit

all_d = [d for ds in delays.values() for d in ds]
late10 = sum(1 for d in all_d if d > 10)
print(f"system-wide right now: avg {sum(all_d)/len(all_d):.1f} min late, "
      f"{late10} of {len(all_d)} trips 10+ min late")

print("\nmost-delayed routes right now (avg minutes late):")
ranked = sorted(delays.items(), key=lambda kv: -sum(kv[1]) / len(kv[1]))
for route, ds in ranked[:5]:
    print(f"  route {route}: {sum(ds)/len(ds):.1f} min ({len(ds)} trips)")