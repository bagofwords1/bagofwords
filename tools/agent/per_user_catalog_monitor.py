#!/usr/bin/env python3
"""Snapshot what per-user sign-in did, from the app database (live-run helper).

    cd backend && uv run python ../tools/agent/per_user_catalog_monitor.py [--db db/agent.db]

Prints, per person and connection: their saved sign-in (auth mode only, never
the secret), every indexing run of theirs (why it started, who started it,
status, items) and the tables in their own catalog on each agent.
"""
import argparse
import json
import sqlite3


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db", default="db/agent.db")
    args = p.parse_args()
    db = sqlite3.connect(args.db)
    db.row_factory = sqlite3.Row
    users = {r["id"]: r["email"] for r in db.execute("select id, email from users")}
    conns = {r["id"]: f'{r["name"]} ({r["type"]}, {r["auth_policy"]})'
             for r in db.execute("select id, name, type, auth_policy from connections")}
    agents = {r["id"]: r["name"] for r in db.execute("select id, name from data_sources where deleted_at is null")}

    out = {"sign_ins": [], "runs": [], "catalogs": []}
    for r in db.execute("select user_id, connection_id, auth_mode, created_at from user_connection_credentials where is_active = 1"):
        out["sign_ins"].append({"who": users.get(r["user_id"]), "connection": conns.get(r["connection_id"]),
                                "auth_mode": r["auth_mode"], "at": r["created_at"]})
    for r in db.execute("""select connection_id, user_id, status, trigger_source, triggered_by_user_id,
                                  created_at, finished_at, stats_json, error
                           from connection_indexings order by created_at"""):
        stats = json.loads(r["stats_json"]) if r["stats_json"] else {}
        out["runs"].append({
            "scope": users.get(r["user_id"], "org (service account)") if r["user_id"] else "org (service account)",
            "connection": conns.get(r["connection_id"]), "trigger": r["trigger_source"],
            "started_by": users.get(r["triggered_by_user_id"]), "status": r["status"],
            "items": stats.get("table_count"), "created": r["created_at"], "finished": r["finished_at"],
            "error": r["error"],
        })
    for r in db.execute("""select user_id, data_source_id, count(*) n, group_concat(table_name, ', ') names
                           from user_data_source_tables where is_accessible = 1
                           group by user_id, data_source_id"""):
        names = sorted((r["names"] or "").split(", "))
        out["catalogs"].append({"who": users.get(r["user_id"]), "agent": agents.get(r["data_source_id"]),
                                "tables": r["n"], "names": names if len(names) <= 8 else names[:8] + ["..."]})
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
