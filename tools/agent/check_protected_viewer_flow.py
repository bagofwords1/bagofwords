"""Check the same saved entity and dashboard before or after an external grant change."""
import argparse
import csv
import io
import os

import requests


def check_viewer(args, token, company, amount):
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {token}", "X-Organization-Id": args.org})
    base = args.api.rstrip("/")
    dashboard = f"{base}/d/{args.dashboard}"

    def fetch(method, url, **kwargs):
        response = session.request(method, url, timeout=90, **kwargs)
        response.raise_for_status()
        return response

    expected = [] if company is None else [{"company_id": company, "amount": amount}]
    entity = fetch("POST", f"{base}/entities/{args.entity}/run", json={}).json()
    assert entity["data"]["rows"] == expected, "Entity returned unexpected rows"
    assert fetch("GET", dashboard + "/content").json()["mode"] == "doc"
    queries = fetch("GET", dashboard + "/queries_with_steps").json()
    assert len(queries) == 1, "Expected the single-chart acceptance fixture"
    query = queries[0]
    assert query["default_step"]["data"]["rows"] == expected, "Initial chart rows differed"
    path = dashboard + "/queries/" + query["id"]
    result = fetch("POST", path + "/run", json={}).json()
    assert result["cached"] is False and result["data"]["rows"] == expected, "Viewer rerun differed"
    rows = list(csv.DictReader(io.StringIO(fetch("GET", path + "/export").content.decode("utf-8-sig"))))
    assert rows == [{k: str(v) for k, v in row.items()} for row in expected], "CSV differed"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("api", "org", "entity", "dashboard"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--stage", choices=["granted", "revoked"], required=True)
    args = parser.parse_args()
    check_viewer(args, os.environ["BOW_DEMO1_TOKEN"], 101, 10)
    check_viewer(args, os.environ["BOW_DEMO2_TOKEN"], 202 if args.stage == "granted" else None, 90)
    print(f"Both viewers passed ({args.stage})")
