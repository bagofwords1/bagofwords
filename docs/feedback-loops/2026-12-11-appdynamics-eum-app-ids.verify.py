"""Loop B harness: the real AppDynamicsClient over real HTTP against the mock
controller (tools/appdynamics/mock_controller.py), which serves Browser (301)
and Mobile (302) apps that `/rest/applications` does not list.

Run (mock on :8090 first):
  cd backend && BOW_DATABASE_URL=sqlite:///db/app.db TESTING=true \
    uv run python ../docs/feedback-loops/2026-12-11-appdynamics-eum-app-ids.verify.py
Exit code 0 = every check passed.
"""
import os
import sys

from app.data_sources.clients.appdynamics_client import AppDynamicsClient

client = AppDynamicsClient(
    controller_url=os.environ.get("APPD_MOCK_URL", "http://127.0.0.1:8090"),
    account_name="customer1", username="admin", password="Secret123!",
)

CHECKS = [
    ("browser app by numeric id: metric_data rollup",
     {"table": "metric_data", "application": 301, "rollup": True,
      "metric_path": "End User Experience|App|End User Response Time (ms)"},
     lambda df: len(df) == 1 and {"value", "sum"} <= set(df.columns) and df["value"].iloc[0] > 0),
    ("browser app by id string: metric_browse",
     {"table": "metric_browse", "application": "301", "metric_path": "End User Experience"},
     lambda df: set(df["name"]) == {"App", "Base Pages"}),
    ("mobile app by numeric id: metric_data series (wildcard metric)",
     {"table": "metric_data", "application": 302, "duration_in_mins": 30,
      "metric_path": "Mobile|Apps|Android|com.example.wallet|*"},
     lambda df: len(df) > 0 and set(df["metricName"]) == {"Network Requests per Minute", "Crashes per Minute"}),
    ("APM app by name: unchanged",
     {"table": "metric_data", "application": "retail-banking", "rollup": True,
      "metric_path": "Business Transaction Performance|Business Transactions|*|*|Calls per Minute"},
     lambda df: len(df) == 4 and set(df["application_name"]) == {"retail-banking"}),
    ("APM estate span: unchanged",
     {"table": "tiers"},
     lambda df: len(df) == 5),
]

failed = 0
for label, spec, ok in CHECKS:
    try:
        df = client.execute_query(spec)
        good = ok(df)
        print(f"{'PASS' if good else 'FAIL'}  {label}  rows={len(df)}")
        failed += 0 if good else 1
    except Exception as e:  # noqa: BLE001 — report and continue
        print(f"FAIL  {label}  {type(e).__name__}: {e}")
        failed += 1

# Unknown numeric id: the controller's own error must reach the caller.
try:
    client.execute_query({"table": "metric_data", "application": 999999,
                          "metric_path": "End User Experience|App|End User Response Time (ms)"})
    print("FAIL  unknown id: no error raised")
    failed += 1
except Exception as e:  # noqa: BLE001
    good = "Invalid application id 999999 is specified" in str(e)
    print(f"{'PASS' if good else 'FAIL'}  unknown id surfaces controller error  {type(e).__name__}: {e}")
    failed += 0 if good else 1

# Unknown name: rejected locally, with the numeric-ID hint.
try:
    client.execute_query({"table": "metric_data", "application": "storefront-web",
                          "metric_path": "End User Experience|App|End User Response Time (ms)"})
    print("FAIL  unknown name: no error raised")
    failed += 1
except ValueError as e:
    good = "numeric application ID" in str(e)
    print(f"{'PASS' if good else 'FAIL'}  unlisted name gets numeric-ID hint  {e}")
    failed += 0 if good else 1

print(f"\n{len(CHECKS) + 2 - failed}/{len(CHECKS) + 2} checks passed")
sys.exit(1 if failed else 0)
