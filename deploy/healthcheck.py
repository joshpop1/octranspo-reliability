"""Alert if the collector stops saving data.

Run every 30 minutes by a systemd timer. If the newest row in the database is older
than STALE_MINUTES, or the disk is nearly full, it sends a push notification
through ntfy.sh (free, no account). Set NTFY_TOPIC in .env and subscribe to that
topic in the ntfy phone app. It alerts once when something breaks and once when it
recovers, so you don't get a notification every 30 minutes.

It also pings healthchecks.io (HC_PING_URL in .env) on every run. That service alerts
you if the pings stop, which covers the case where the whole server is down and this
script can't run at all.
"""
import os
import shutil
import sqlite3
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent.parent
load_dotenv(HERE / ".env")
DB_PATH = HERE / "data" / "octranspo.db"
FLAG = HERE / "data" / ".alert_active"
STALE_MINUTES = 20
MIN_FREE_GB = 3
TOPIC = os.environ.get("NTFY_TOPIC")
HC_PING_URL = os.environ.get("HC_PING_URL")


def problems():
    found = []
    try:
        db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
        last = db.execute("SELECT MAX(poll_ts) FROM trip_updates").fetchone()[0]
    except Exception as e:
        return [f"can't read database: {e}"]
    if last is None:
        found.append("database has no trip rows")
    else:
        age_min = (time.time() - last) / 60
        if age_min > STALE_MINUTES:
            found.append(f"no new trip data for {age_min:.0f} min")
    free_gb = shutil.disk_usage(HERE).free / 1e9
    if free_gb < MIN_FREE_GB:
        found.append(f"only {free_gb:.1f} GB of disk left")
    return found


def notify(title, msg, priority="default"):
    print(f"{title}: {msg}")
    if not TOPIC:
        print("(NTFY_TOPIC not set, no push sent)")
        return
    requests.post(
        f"https://ntfy.sh/{TOPIC}",
        data=msg.encode(),
        headers={"Title": title, "Priority": priority},
        timeout=15,
    )


def ping_healthchecks(found):
    """Tell healthchecks.io we're alive: /fail if something is wrong."""
    if not HC_PING_URL:
        return
    url = HC_PING_URL + ("/fail" if found else "")
    try:
        requests.post(url, data="; ".join(found).encode() or b"OK", timeout=15)
    except Exception as e:
        print(f"healthchecks.io ping failed: {e}")


def main():
    found = problems()
    ping_healthchecks(found)
    if found and not FLAG.exists():
        notify("OC Transpo collector problem", "; ".join(found), priority="high")
        FLAG.touch()
    elif not found and FLAG.exists():
        notify("OC Transpo collector recovered", "Data is coming in again.")
        FLAG.unlink()
    else:
        print("still broken: " + "; ".join(found) if found else "OK")


if __name__ == "__main__":
    main()
