"""Client-level live loop for Power BI item-shared model probing (PR #2221):
PowerBIClient.get_schemas against the real tenant as a delegated user, with
the catalog padded by --pad models Power BI no longer has (random ids, which
the API answers 404) so more unlisted models are known than the probe cap.

Loop: docs/feedback-loops/powerbi-probe-pacing-live.md

    cd backend
    set -a; . /path/outside/the/repo/pbi.env; set +a
    BOW_DATABASE_URL=sqlite:///db/app.db uv run python \
        ../tools/agent/live_powerbi_probe_pacing_client.py background|waited|forced|near_expiry

near_expiry: real requests, but the client believes the token has LEFT
seconds left (default 340). Prints only metadata (model names, HTTP
statuses, timings); never a token. Secrets from the environment only:
PBI_TENANT_ID, PBI_CLIENT_ID, PBI_CLIENT_SECRET, PBI_MEMBER_UPN,
PBI_DEMO_PASSWORD."""
import os, sys, time, uuid, json, threading, logging
sys.path.insert(0, os.getcwd())
logging.basicConfig(level=logging.WARNING)
import requests

def _token(upn=None):
    """Service-principal token, or a delegated one for `upn` (password grant:
    the same token "Sign in with Microsoft" stores; the hosted login page
    cannot render in the sandbox)."""
    data = {"client_id": os.environ["PBI_CLIENT_ID"], "client_secret": os.environ["PBI_CLIENT_SECRET"],
            "scope": "https://analysis.windows.net/powerbi/api/.default"}
    if upn:
        data.update(grant_type="password", username=upn, password=os.environ["PBI_DEMO_PASSWORD"])
    else:
        data.update(grant_type="client_credentials")
    r = requests.post(f"https://login.microsoftonline.com/{os.environ['PBI_TENANT_ID']}/oauth2/v2.0/token",
                      data=data, timeout=30)
    r.raise_for_status()
    return r.json()
from app.data_sources.clients.powerbi_client import PowerBIClient
from app.data_sources.clients.discovery import require_complete_discovery

B = "https://api.powerbi.com/v1.0/myorg"
scenario = sys.argv[1]
PAD = int(os.environ.get("PAD", "93"))

# Real catalog (as the SP indexed it): every model with its workspace.
spt = _token()["access_token"]
H = {"Authorization": f"Bearer {spt}"}
real = []
for w in requests.get(f"{B}/groups", headers=H).json()["value"]:
    for d in requests.get(f"{B}/groups/{w['id']}/datasets", headers=H).json()["value"]:
        real.append({"datasetId": d["id"], "workspaceId": w["id"], "workspaceName": w["name"], "datasetName": d["name"]})

def entry(m):
    return {"columns": [{"name": "id", "dtype": "int64"}], "pks": [], "fks": [],
            "metadata_json": {"powerbi": dict(m, tableName="T")}}

pad_name = os.environ.get("PBI_PAD_WORKSPACE", "obo-itemshare2")
pad_ws = next(m["workspaceId"] for m in real if m["workspaceName"] == pad_name)
synthetic = [{"datasetId": str(uuid.uuid4()), "workspaceId": pad_ws, "workspaceName": pad_name,
              "datasetName": f"gone_{i:03d}"} for i in range(PAD)]
prior = {f"{m['datasetName']}/T": entry(m) for m in real + synthetic}

tok = _token(os.environ["PBI_MEMBER_UPN"])
c = PowerBIClient(tenant_id=os.environ["PBI_TENANT_ID"], client_id=os.environ["PBI_CLIENT_ID"],
                  client_secret=os.environ["PBI_CLIENT_SECRET"], access_token=tok["access_token"])
c.connect()
log, lock = [], threading.Lock()
t0 = time.monotonic()
orig = c._http.request
def rec(method, url, **kw):
    r = orig(method, url, **kw)
    if url.endswith("/executeQueries"):
        kind = "probe" if "/v1.0/myorg/datasets/" in url else "read"
        with lock:
            log.append((time.monotonic() - t0, kind, r.status_code))
    return r
c._http.request = rec

class Run:
    def staged(self, *a, **k): return None
    def put(self, *a, **k): pass

kw = {"prior_tables": prior}
if scenario in ("background", "forced", "near_expiry"):
    kw["unit_sink"] = Run()
if scenario == "forced":
    kw["force_refresh"] = True
if scenario == "near_expiry":
    # Pretend the token has `LEFT` seconds left (real requests, shifted clock).
    left = float(os.environ.get("LEFT", "340"))
    exp = c._token_expires_at()
    shift = (exp - time.time()) - left
    PowerBIClient._probe_wallclock = staticmethod(lambda: time.time() + shift)

res = c.get_schemas(**kw)
elapsed = time.monotonic() - t0
try:
    res = require_complete_discovery(c, res)
    complete = True
except Exception as e:
    complete = f"INCOMPLETE: {e}"

names = sorted({t.name.split('/')[0] for t in res})
probes = [x for x in log if x[1] == "probe"]
reads = [x for x in log if x[1] == "read"]
from collections import Counter
times = sorted(x[0] for x in log)
busiest = max((sum(1 for b in times if a <= b < a + 60) for a in times), default=0)
burst, rate = PowerBIClient.PROBE_BURST, PowerBIClient.PROBE_RATE_PER_S
over = [(n, round(at, 1)) for n, at in enumerate(times, 1) if n > burst + rate * at + 1]
print(json.dumps({
    "scenario": scenario, "elapsed_s": round(elapsed, 1), "discovery_complete": complete,
    "models_published": len(names), "real_models_published": sorted(n for n in names if not n.startswith("gone_")),
    "padded_models_published": sum(1 for n in names if n.startswith("gone_")),
    "probes": len(probes), "probe_status": dict(Counter(x[2] for x in probes)),
    "reads": len(reads), "read_status": dict(Counter(x[2] for x in reads)),
    "http_429": sum(1 for x in log if x[2] == 429),
    "busiest_minute": busiest, "over_bucket_points": over[:5],
    "unprobed": len(c.unprobed_dataset_ids()), "diagnostics": len(c.discovery_diagnostics),
    "last_request_s": round(max(times), 1) if times else None,
}, indent=1))
