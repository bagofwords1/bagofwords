r"""Create a network_dir agent over a folder of BI files and a QVD agent whose
paths match QVD files and Qlik apps, through the real API; print each
connection test and write the agent ids to <out.json>.

    cd backend && uv run python ../tools/agent/bi_files/setup_connections.py out.json \
        --share /data/bi_share --qvd-paths $'/data/qlik/qvd/*.qvd\n/data/qlik/apps/*.qvf'
"""
import argparse, json, os, httpx
p = argparse.ArgumentParser()
p.add_argument("out")
p.add_argument("--share", default="/data/bi_share")
p.add_argument("--qvd-paths", default="/data/qlik/qvd/*.qvd\n/data/qlik/apps/*.qvf")
a = p.parse_args()
c = httpx.Client(base_url="http://localhost:8000", timeout=120, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": os.environ.get("BOW_EMAIL", "admin@example.com"), "password": os.environ.get("BOW_PASSWORD", "Password123!")}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
out = {}
for name, typ, cfg in [
    ("BI share", "network_dir", {"root_path": a.share}),
    ("Qlik apps", "qvd", {"file_paths": a.qvd_paths}),
]:
    t = c.post("/api/data_sources/test_connection", json={"name": name, "type": typ, "config": cfg, "credentials": {"auth_type": "none"} if typ == "network_dir" else {}}, headers=H)
    print(name, "test_connection", t.status_code, t.text[:600])
    r = c.post("/api/data_sources", json={"name": name, "type": typ, "config": cfg, "credentials": {"auth_type": "none"} if typ == "network_dir" else {}, "auth_policy": "system_only"}, headers=H)
    print(name, "create", r.status_code, r.text[:300])
    out[typ] = r.json()["id"]
json.dump(out, open(a.out, "w"))
print(json.dumps(out))
