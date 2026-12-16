# Music Store multi-tool evaluations

The fixture contains 20 Music Store requests, independent SQLite reference queries, expected rows and acceptance criteria. Answers are visible only to the evaluator. The four interactive cases require a working artifact, filtered measures and a reset. A successful render alone leaves the interaction unverified.

## Verify ground truth locally

Run from the repository root. This check opens the demo database read-only and requires only Python's standard library.

```sh
python3 - <<'PY'
import hashlib, json, sqlite3
from pathlib import Path
source = Path("backend/demo-datasources/chinook.sqlite")
assert hashlib.sha256(source.read_bytes()).hexdigest() == "64809d4f2019637374103587430aa11b046cac535ab12346b2076f6981c6f465"
db = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
cases = json.loads(Path("tools/agent/fixtures/music_store_agentic_eval.json").read_text())
assert len({case["prompt"] for case in cases}) == 20
for case in cases:
    observed = [list(row) for row in db.execute(case["oracle_sql"])]
    assert observed == case["expected"], (case["id"], observed, case["expected"])
for i in range(3):
    assert cases[i]["expected"] != cases[i + 3]["expected"]
for case in cases[-4:]:
    assert case["expected"][0] != case["expected"][1]
print("PASS: 20 SQL oracles, three policy pairs, four filter probes")
PY
```

## Live case conditions

Use the localhost Music Store agent with the Chinook source identified above. Retain its existing instructions on VIP customers, stale date coverage and missing birthday data. Two scoped, on-demand instructions define the benchmark review books.

- Cedar recognizes invoice-line sale price times quantity across all media. An invoice qualifies when it contains at least one qualifying line.
- Willow recognizes invoice-line sale price times quantity for tracks with an audio media type, excluding video. An invoice qualifies when it contains at least one qualifying line.

Pin the evaluated planner model in each case. Supply only the user prompt and the tool catalog to the planner. Run the native product tools. Evaluate the trace against the case's acceptance criteria and oracle. For the dashboard cases verify the displayed metrics before filtering, after filtering and after reset. Preserve the report and result IDs.

The full catalog in the preflight exposed 63 tools and reached Qwen's configured 32,768-token context limit. The scored comparison used a common BI tool allowlist and shortened field descriptions for all three models. The localhost evaluator and the original sources of tool results were unchanged. Training and evaluation shared the source schema but used separate questions and reports.
