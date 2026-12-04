OC Transpo reliability predictor

Personal portfolio project. Goal: predict whether an OC Transpo trip will be cancelled or run 10+ min late, for a given route/stop/time. A backward-looking tracker already exists (Better Transit Ottawa, bettertransitottawa.ca/tracker), so this project's angle is prediction, not another dashboard.

The owner is a computer engineering student, comfortable with Python/ML coursework but newer to deployment, servers and Windows tooling. Explain steps plainly and keep commands copy-pasteable. He's targeting QA/test-automation and data/quant roles, so tests, CI and data-quality checks matter.

Current state (Dec 4, 2026)
collector.py polls GTFS-RT every 60s and writes to data/octranspo.db (SQLite, WAL mode):
trip_updates: one row per trip per poll, upcoming stop only (next_stop_id, next_stop_seq, next_arrival_time, trip_status where 3 = CANCELED, n_stops_skipped)
vehicle_positions: one row per vehicle per poll (lat/lon, trip_id, vehicle_id)
Downloads the static schedule zip daily between 1 and 2 AM Ottawa time (OC Transpo's requested window), saving it to data/gtfs_static/GTFSExport_YYYY-MM-DD.zip only when it changed.
deploy/ holds the server setup: setup.sh (one-time VM setup), systemd units for the collector (Restart=always) and a 30-min health-check timer, and healthcheck.py (push alert via ntfy.sh if no new data for 20 min or disk < 3 GB; topic in .env as NTFY_TOPIC). SSH key for the VM: ~/.ssh/oracle_octranspo.
DEPLOYED Dec 4, 2026: collector runs 24/7 on Oracle VM.Standard.E2.1.Micro (1 GB RAM + 2 GB swapfile, Ubuntu, Toronto), user ubuntu, IP is in the `ssh octranspo` alias in ~/.ssh/config (kept out of the repo). Code lives in /home/ubuntu/octranspo-tracker (copied with scp, not git yet). The server DB is the real dataset; don't run the collector locally too. A1.Flex was out of capacity.
check.py is a health check: row counts, cancelled trips, and delays computed against the schedule.
Works locally on Windows. Tested: about 530 live trips match the schedule, average delay looks realistic.
Key facts about the feed
Base: https://nextrip-public-api.azure-api.net/octranspo/
Trip updates: gtfs-rt-tp/beta/v1/TripUpdates
Vehicle positions: gtfs-rt-vp/beta/v1/VehiclePositions
Default format is protobuf (?format=json also exists). Auth header: Ocp-Apim-Subscription-Key.
Static GTFS: https://oct-gtfs-emasagcnfmcgeham.z01.azurefd.net/public-access/GTFSExport.zip
The feed does NOT populate arrival.delay; it only gives absolute arrival.time. Delay = predicted arrival − scheduled arrival from stop_times.txt, matched on (trip_id, stop_sequence), falling back to (trip_id, stop_id). GTFS times can exceed 24:00 (relative to the service day), so pick today's or yesterday's service day, whichever is closest to the prediction. See check.py.
No service alerts feed. OC Transpo's old developer page warned against "data harvesting" with the key, so keep polling gentle (60s) and don't hammer the API.
Environment notes (owner's Windows laptop)
Project lives in C:\dev\octranspo-tracker. Don't move projects into Documents or Desktop: those are synced to OneDrive.
Months of random EPERM / "operation not permitted" errors and hanging file reads were caused by the NordVPN Threat Protection malware scanner (mshield.sys minifilter). Malware scanner is now OFF. If file-permission weirdness comes back, check that first.
venv is .venv (created by VS Code, Python 3.12). Activate with .venv\Scripts\activate. Anaconda's (base) also auto-activates; use python -m pip, not bare pip.
API key is in .env as OCT_API_KEY. Never commit .env or data/.
Next steps
Deploy the collector to run 24/7 on an Oracle Cloud Always Free VM (Ubuntu, home region Canada Southeast/Toronto). Pick only "Always Free-eligible" shapes and never upgrade the account. Run it with systemd (Restart=always), and add a daily check that alerts if the DB stops growing.
Add pytest tests for parsing and delay/label logic, GitHub Actions CI, and data-quality checks (duplicate rows, impossible delays, gaps in coverage).
Once about 3-4 weeks of data exist: build labels (cancelled; 10+ min late), a baseline (historical rate per route/hour), then LightGBM with features like hour, weekday, school day, weather, earlier cancellations that day, and lateness of earlier trips on the same block. Use a time-based train/test split, never a random one.
Streamlit demo app and a README with findings.