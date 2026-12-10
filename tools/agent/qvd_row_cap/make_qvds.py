r"""Write synthetic QVD files for the QVD row-cap loop: a large fact table in
load order (oldest orders first) and a small dimension table. All values are
generated; nothing here is real data.

    cd backend && uv run python ../tools/agent/qvd_row_cap/make_qvds.py <out dir> [--rows 2000000]

Needs the converter's dev example: `cargo build --release --example parquet2qvd`
in tools/qvd2parquet.
"""
import argparse
import subprocess
import tempfile
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[3]
P2Q = ROOT / "tools" / "qvd2parquet" / "target" / "release" / "examples" / "parquet2qvd"

p = argparse.ArgumentParser()
p.add_argument("out")
p.add_argument("--rows", type=int, default=2_000_000)
a = p.parse_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)

with tempfile.TemporaryDirectory() as tmp:
    orders = Path(tmp) / "orders.parquet"
    regions = Path(tmp) / "regions.parquet"
    # ~2,500 orders a day from 2019-01-01: order date grows with the row number,
    # as a QVD that is appended to by a daily reload would.
    duckdb.sql(f"""
        COPY (
          SELECT i AS order_id,
                 strftime(DATE '2019-01-01' + CAST(i // 2500 AS INTEGER), '%Y-%m-%d') AS order_date,
                 1 + (i * 7) % 5 AS region_id,
                 ['Hardware', 'Software', 'Services', 'Support'][1 + (i * 13) % 4] AS category,
                 round(10 + ((i * 2654435761) % 100000) / 100.0, 2) AS amount
          FROM range({a.rows}) t(i)
        ) TO '{orders}' (FORMAT parquet)
    """)
    duckdb.sql(f"""
        COPY (SELECT * FROM (VALUES (1, 'North'), (2, 'South'), (3, 'East'), (4, 'West'), (5, 'Central'))
              t(region_id, region_name)) TO '{regions}' (FORMAT parquet)
    """)
    for src, name in ((orders, "sales_orders.qvd"), (regions, "regions.qvd")):
        subprocess.run([str(P2Q), str(src), str(out / name)], check=True)
        print(out / name, (out / name).stat().st_size, "bytes")
