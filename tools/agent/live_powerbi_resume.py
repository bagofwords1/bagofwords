"""Loop B (live): Power BI discovery resumes an interrupted crawl.

For each identity (service principal, demo1, demo2) stop a real tenant crawl
after two models, then check the next attempt introspects only the rest and
yields the identical catalog. Secrets come from env only:
PBI_TENANT_ID PBI_CLIENT_ID PBI_CLIENT_SECRET DEMO1_EMAIL DEMO1_PASSWORD
DEMO2_EMAIL DEMO2_PASSWORD.  Run: cd backend && uv run python ../tools/agent/live_powerbi_resume.py
"""
import os, sys, requests
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "backend"))
from app.data_sources.clients.powerbi_client import PowerBIClient
from app.data_sources.clients.progress import IndexingCancelled

T = os.environ["PBI_TENANT_ID"]; C = os.environ["PBI_CLIENT_ID"]; S = os.environ["PBI_CLIENT_SECRET"]
def token(user=None, pw=None):
    data = {"client_id": C, "client_secret": S, "scope": "https://analysis.windows.net/powerbi/api/.default"}
    data.update({"grant_type": "password", "username": user, "password": pw} if user else {"grant_type": "client_credentials"})
    return requests.post(f"https://login.microsoftonline.com/{T}/oauth2/v2.0/token", data=data, timeout=30).json()["access_token"]

class Sink:
    def __init__(self, staged=None): self.units = dict(staged or {}); self.reused = 0
    def staged(self, k):
        p = self.units.get(k)
        if p is not None: self.reused += 1
        return p
    def put(self, k, p, version=None): self.units.setdefault(k, p)

def catalog(ts): return {(t.metadata_json["powerbi"]["datasetId"], t.name): tuple(sorted(c.name for c in t.columns)) for t in ts}

def introspections(client):
    seen = []
    orig = client.get_dataset_tables_with_reason
    def wrapped(ws, ds): seen.append(ds); return orig(ws, ds)
    client.get_dataset_tables_with_reason = wrapped
    return seen

for who, tok in [("service principal", token()), ("demo1", token(os.environ["DEMO1_EMAIL"], os.environ["DEMO1_PASSWORD"])), ("demo2", token(os.environ["DEMO2_EMAIL"], os.environ["DEMO2_PASSWORD"]))]:
    full = catalog(PowerBIClient(access_token=tok).get_schemas(force_refresh=True))
    sink = Sink()
    c1 = PowerBIClient(access_token=tok)
    def stop_after(phase, item, done, total):
        if phase == "model_introspection" and item is not None and done >= 2:
            raise IndexingCancelled()
    try:
        c1.get_schemas(force_refresh=True, unit_sink=sink, progress_callback=stop_after); stopped = False
    except IndexingCancelled:
        stopped = True
    staged = {k.split(":", 1)[1] for k in sink.units}
    c2 = PowerBIClient(access_token=tok); seen = introspections(c2)
    resumed = Sink(sink.units)
    tables = c2.get_schemas(force_refresh=True, unit_sink=resumed)
    print(f"{who}: full={len(full)} tables; stopped={stopped} with {len(staged)} model(s) staged; "
          f"resume reused {resumed.reused}, re-introspected staged={len(set(seen) & staged)}, "
          f"introspected {len(set(seen))} remaining; catalog identical={catalog(tables) == full}")
