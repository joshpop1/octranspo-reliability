"""
OC Transpo data collector.

Every 60 seconds: grabs the live Trip Updates + Vehicle Positions feeds and saves them to SQLite.
Once a day (1-2 AM Ottawa time): downloads the static schedule zip, keeping a copy only when it changed.

Run it with:  python collector.py
Stop it with: Ctrl+C
"""

import hashlib
import logging
import logging.handlers
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from google.transit import gtfs_realtime_pb2

# ---------- settings ----------
HERE = Path(__file__).resolve().parent  # project folder, so it works from any working directory
load_dotenv(HERE / ".env")  # reads your key from the .env file
API_KEY = os.environ.get("OCT_API_KEY")
if not API_KEY:
    raise SystemExit("No API key found. Put OCT_API_KEY=yourkey in a file called .env")

BASE = "https://nextrip-public-api.azure-api.net/octranspo"
TRIP_URL = f"{BASE}/gtfs-rt-tp/beta/v1/TripUpdates"
VEHICLE_URL = f"{BASE}/gtfs-rt-vp/beta/v1/VehiclePositions"
STATIC_URL = "https://oct-gtfs-emasagcnfmcgeham.z01.azurefd.net/public-access/GTFSExport.zip"

POLL_SECONDS = 60
TZ = ZoneInfo("America/Toronto")
DATA_DIR = HERE / "data"
STATIC_DIR = DATA_DIR / "gtfs_static"
DB_PATH = DATA_DIR / "octranspo.db"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        # rotate at 5 MB, keep 3 old files, so the log can never fill the disk
        logging.handlers.RotatingFileHandler(HERE / "collector.log", maxBytes=5_000_000, backupCount=3),
    ],
)
log = logging.getLogger("collector")


# ---------- database ----------
def open_db():
    DATA_DIR.mkdir(exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")  # safer if the script gets killed mid-write
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS trip_updates (
            poll_ts INTEGER,          -- when we fetched it (unix seconds)
            feed_ts INTEGER,          -- when OC Transpo generated the feed
            trip_id TEXT,
            route_id TEXT,
            direction_id INTEGER,
            start_date TEXT,
            start_time TEXT,
            trip_status INTEGER,      -- 0=scheduled, 1=added, 2=unscheduled, 3=CANCELED
            vehicle_id TEXT,
            next_stop_id TEXT,        -- the upcoming stop
            next_stop_seq INTEGER,
            next_arrival_delay INTEGER,  -- seconds late (negative = early)
            next_arrival_time INTEGER,
            n_stops_skipped INTEGER
        );
        CREATE TABLE IF NOT EXISTS vehicle_positions (
            poll_ts INTEGER,
            feed_ts INTEGER,
            vehicle_id TEXT,
            trip_id TEXT,
            route_id TEXT,
            lat REAL,
            lon REAL,
            bearing REAL,
            speed REAL,
            vehicle_ts INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_tu_trip ON trip_updates(trip_id, poll_ts);
        CREATE INDEX IF NOT EXISTS idx_vp_vehicle ON vehicle_positions(vehicle_id, poll_ts);
        """
    )
    return db


# ---------- fetching ----------
def fetch_feed(url):
    resp = requests.get(url, headers={"Ocp-Apim-Subscription-Key": API_KEY}, timeout=30)
    resp.raise_for_status()
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(resp.content)
    return feed


def trip_rows(feed, poll_ts):
    rows = []
    for ent in feed.entity:
        if not ent.HasField("trip_update"):
            continue
        tu = ent.trip_update
        stops = list(tu.stop_time_update)
        nxt = stops[0] if stops else None
        delay = arr_time = None
        if nxt is not None:
            if nxt.HasField("arrival"):
                delay = nxt.arrival.delay if nxt.arrival.HasField("delay") else None
                arr_time = nxt.arrival.time if nxt.arrival.HasField("time") else None
            elif nxt.HasField("departure"):
                delay = nxt.departure.delay if nxt.departure.HasField("delay") else None
                arr_time = nxt.departure.time if nxt.departure.HasField("time") else None
        skipped = sum(1 for s in stops if s.schedule_relationship == 1)  # 1 = SKIPPED
        rows.append((
            poll_ts, feed.header.timestamp,
            tu.trip.trip_id, tu.trip.route_id,
            tu.trip.direction_id if tu.trip.HasField("direction_id") else None,
            tu.trip.start_date, tu.trip.start_time,
            tu.trip.schedule_relationship,
            tu.vehicle.id if tu.HasField("vehicle") else None,
            nxt.stop_id if nxt else None,
            nxt.stop_sequence if nxt else None,
            delay, arr_time, skipped,
        ))
    return rows


def vehicle_rows(feed, poll_ts):
    rows = []
    for ent in feed.entity:
        if not ent.HasField("vehicle"):
            continue
        v = ent.vehicle
        rows.append((
            poll_ts, feed.header.timestamp,
            v.vehicle.id, v.trip.trip_id, v.trip.route_id,
            v.position.latitude, v.position.longitude,
            v.position.bearing, v.position.speed,
            v.timestamp,
        ))
    return rows


# ---------- static schedule ----------
def download_static_if_needed(state, force=False):
    """Download the schedule zip once a day between 1 and 2 AM, as OC Transpo asks."""
    now = datetime.now(TZ)
    today = now.date().isoformat()
    in_window = now.hour == 1
    if not force and (not in_window or state.get("static_date") == today):
        return
    try:
        resp = requests.get(STATIC_URL, timeout=120)
        resp.raise_for_status()
        digest = hashlib.sha256(resp.content).hexdigest()
        state["static_date"] = today
        if digest == state.get("static_hash"):
            log.info("Static schedule unchanged")
            return
        STATIC_DIR.mkdir(parents=True, exist_ok=True)
        path = STATIC_DIR / f"GTFSExport_{today}.zip"
        path.write_bytes(resp.content)
        state["static_hash"] = digest
        log.info("Saved new static schedule: %s (%.1f MB)", path, len(resp.content) / 1e6)
    except Exception as e:
        log.error("Static schedule download failed: %s", e)


def latest_static_hash():
    files = sorted(STATIC_DIR.glob("GTFSExport_*.zip"))
    if not files:
        return None
    return hashlib.sha256(files[-1].read_bytes()).hexdigest()


# ---------- main loop ----------
def main():
    db = open_db()
    state = {"static_hash": latest_static_hash(), "last_trip_ts": None, "last_vehicle_ts": None}
    if state["static_hash"] is None:
        log.info("No schedule saved yet, downloading one now")
        download_static_if_needed(state, force=True)

    log.info("Collector started, polling every %ss. Ctrl+C to stop.", POLL_SECONDS)
    while True:
        start = time.time()
        poll_ts = int(start)

        for name, url, to_rows, table, key in [
            ("trips", TRIP_URL, trip_rows, "trip_updates", "last_trip_ts"),
            ("vehicles", VEHICLE_URL, vehicle_rows, "vehicle_positions", "last_vehicle_ts"),
        ]:
            try:
                feed = fetch_feed(url)
                if feed.header.timestamp == state[key]:
                    log.info("%s: feed hasn't changed since last poll, skipping", name)
                    continue
                rows = to_rows(feed, poll_ts)
                placeholders = ",".join("?" * len(rows[0])) if rows else ""
                if rows:
                    db.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
                    db.commit()
                state[key] = feed.header.timestamp
                log.info("%s: saved %d rows", name, len(rows))
            except requests.HTTPError as e:
                code = e.response.status_code if e.response is not None else "?"
                log.error("%s: HTTP %s from OC Transpo", name, code)
                if code == 429:  # too many requests: back off
                    time.sleep(120)
            except Exception as e:
                log.error("%s: %s", name, e)

        download_static_if_needed(state)
        time.sleep(max(0, POLL_SECONDS - (time.time() - start)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Stopped")
