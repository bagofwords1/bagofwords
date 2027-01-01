#!/usr/bin/env python3
"""Write synthetic application logs with one known incident, for loading into XPLG.

    python3 tools/xplg/generate_incident_logs.py <output dir>

The story (T0 is 90 minutes before now, all times UTC). Ground truth for RCA questions:
  T0       orders-db  the audit volume fills up: "No space left on device"
  T0+2m    orders-db  sessions wait on the log writer, connection slots run out
  T0+5m    payments   connection pool timeouts, orders-db named as the target
  T0+5m    checkout   HTTP 502 from payments
  T0+35m   orders-db  the volume is extended, everything recovers
A red herring runs at T0-20m: a deploy of the unrelated `catalog` service.
"""
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
rng = random.Random(7)
now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
t0, start = now - timedelta(minutes=90), now - timedelta(hours=6)
end_incident = t0 + timedelta(minutes=35)


def app(t, level, host, service, trace, message):
    stamp = t.strftime("%Y-%m-%d %H:%M:%S,") + f"{t.microsecond // 1000:03d}"
    return f"{stamp} [{level}] [{host}] [{service}] [trace={trace}] {message}"


files = {"checkout": [], "payments": [], "orders-db": [], "catalog": []}


def add(name, t, level, host, message, trace=None):
    files[name].append((t, app(t, level, host, name, trace or f"{rng.randrange(16**8):08x}", message)))


t = start
while t < now:
    t += timedelta(seconds=rng.uniform(4, 9))
    trace = f"{rng.randrange(16**8):08x}"
    broken = t0 + timedelta(minutes=5) <= t < end_incident
    host = f"web-0{rng.randint(1, 3)}"
    if broken and rng.random() < 0.6:
        add("payments", t, "ERROR", "pay-01", "HikariPool-1 - Connection is not available, request timed out after 30000ms (db=orders-db)", trace)
        add("checkout", t + timedelta(seconds=1), "ERROR", host, "POST /checkout status=502 duration_ms=30112 upstream=payments", trace)
    else:
        add("payments", t, "INFO", "pay-01", f"charge accepted amount={rng.randint(5, 400)}", trace)
        add("checkout", t, "INFO", host, f"POST /checkout status=200 duration_ms={rng.randint(80, 300)} upstream=payments", trace)
    if rng.random() < 0.3:
        add("catalog", t, "INFO", "cat-01", f"GET /items status=200 duration_ms={rng.randint(10, 60)}")

add("catalog", t0 - timedelta(minutes=20), "WARN", "cat-01", "deployment catalog v2.14.0 started, rolling restart")
for m in range(0, 360, 5):
    add("orders-db", start + timedelta(minutes=m), "INFO", "db-01", f"checkpoint complete, active_sessions={rng.randint(18, 30)}")
add("orders-db", t0 - timedelta(minutes=15), "WARN", "db-01", "volume /u02/audit is 95% full")
for m in range(0, 35):
    add("orders-db", t0 + timedelta(minutes=m), "FATAL", "db-01", "could not write audit record to /u02/audit: No space left on device")
for m in range(2, 35):
    add("orders-db", t0 + timedelta(minutes=m, seconds=20), "ERROR", "db-01", "remaining connection slots are reserved, sessions waiting on log writer")
add("orders-db", end_incident, "INFO", "db-01", "volume /u02/audit extended to 200G, writes resumed")

for name, rows in files.items():
    rows.sort(key=lambda r: r[0])
    rows = [line for stamp, line in rows if stamp < now]
    (out / f"{name}.log").write_text("\n".join(rows) + "\n")
    print(name, len(rows), "errors:", sum("[ERROR]" in r or "[FATAL]" in r for r in rows))
print("T0", t0.isoformat())
