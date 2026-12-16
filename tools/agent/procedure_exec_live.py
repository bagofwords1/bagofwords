"""Sandbox for stored procedures on a SQL Server connection: what the agent can
do with an indexed procedure today (read it, call a table-valued function) and
where `EXEC` is refused. See docs/feedback-loops/2026-12-16-mssql-procedure-exec.md.

Needs a disposable SQL Server and the Microsoft ODBC driver 18:

    docker run -d --name bow-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD='<sa password>' -p 14330:1433 \
        mcr.microsoft.com/mssql/server:2022-latest
    sqlcmd -S 127.0.0.1,14330 -U sa -P '<sa password>' -C -v READERPW='<reader password>' \
        -i tools/agent/fixtures/mssql_music_store.sql
    export BOW_SANDBOX_MSSQL='{"host":"127.0.0.1","port":14330,"user":"bow_reader","password":"<reader password>"}'

The fixture builds an invented music store (genres, artists, albums, tracks,
customers, invoices), three procedures (one returns three result sets, one
returns one, one deletes rows) and two inline table-valued functions, and a
`bow_reader` login with db_datareader plus EXECUTE on the procedures.

Then, against a running backend with an admin and an LLM (seed_org.py,
setup_haiku_llm.py):

    cd backend
    uv run python ../tools/agent/procedure_exec_live.py setup    # two agents: routines indexed, tables only
    uv run python ../tools/agent/procedure_exec_live.py probe    # the guards, no LLM
"""
import json
import os
import sys
import time

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
AGENT = "Music Store (SQL Server)"
# The same database with routine indexing off: the agent sees tables only.
AGENT_NO_ROUTINES = "Music Store (tables only)"


def _server() -> dict:
    raw = os.environ.get("BOW_SANDBOX_MSSQL")
    if not raw:
        sys.exit("BOW_SANDBOX_MSSQL is not set (see the module docstring)")
    return json.loads(raw)


def _client() -> tuple[httpx.Client, dict]:
    c = httpx.Client(base_url=BASE, timeout=600)
    tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    return c, {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def setup(name: str = AGENT, index_routines: bool = True) -> None:
    server = _server()
    c, H = _client()
    c.put("/api/organization/onboarding", json={"completed": True, "dismissed": True}, headers=H)
    existing = {d["name"]: d["id"] for d in c.get("/api/data_sources", headers=H).json()}
    ds_id = existing.get(name)
    if not ds_id:
        r = c.post("/api/data_sources", headers=H, json={
            "name": name, "type": "MSSQL",
            # The container's certificate is self-signed.
            "config": {"host": server["host"], "port": server["port"], "database": "MusicStore",
                       "schema": "dbo", "encrypt": False, "index_routines": index_routines},
            "credentials": {"user": server["user"], "password": server["password"]},
            "auth_policy": "system_only",
            "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
        })
        if r.status_code != 200:
            sys.exit(f"create agent -> {r.status_code} {r.text[:400]}")
        ds_id = r.json()["id"]
    names: list = []
    for _ in range(240):
        fr = c.get(f"/api/data_sources/{ds_id}/full_schema", headers=H)
        body = fr.json() if fr.status_code == 200 else {}
        items = body.get("tables", body) if isinstance(body, dict) else body
        names = [t.get("name") for t in items] if isinstance(items, list) else []
        if names and (not index_routines or any("usp_" in (n or "") for n in names)):
            break
        time.sleep(2)
    r = c.put(f"/api/data_sources/{ds_id}/update_tables_status",
              json={"activate": names, "deactivate": []}, headers=H)
    print(json.dumps({"agent": ds_id, "indexed": sorted(names), "activate": r.status_code}, indent=2))


def probe() -> None:
    """Run the three checks on the statements the agent writes, without an
    LLM: the code scan of generated Python, the read-only check of the final
    SQL, and the table scope (every music-store table and routine enabled)."""
    from app.ai.code_execution.code_execution import UnsafePythonError, validate_python_code
    from app.ai.code_execution.sql_guard import ReadOnlyViolation, check_sql
    from app.ai.code_execution.table_scope import TableScope, TableScopeViolation, check_table_scope

    enabled = ["Genres", "Artists", "Albums", "Tracks", "Customers", "Invoices", "InvoiceLines",
               "usp_CustomerListeningProfile", "usp_TopArtistsByRevenue", "usp_PurgeInvoicesBefore",
               "fn_CustomerGenreSpend", "fn_CustomerRecentInvoices"]
    scope = TableScope(active=frozenset(("dbo", n.lower()) for n in enabled))

    cases = {
        "EXEC, multi-result procedure": "EXEC dbo.usp_CustomerListeningProfile @CustomerId = 8",
        "EXECUTE, single-result procedure": "EXECUTE dbo.usp_TopArtistsByRevenue @Year = 2024",
        "EXEC, writing procedure": "EXEC dbo.usp_PurgeInvoicesBefore @Cutoff = '2024-01-01'",
        "SELECT from table-valued function": "SELECT * FROM dbo.fn_CustomerGenreSpend(8)",
        "SELECT from table": "SELECT TOP 5 * FROM dbo.Customers",
    }
    rows = []
    for label, sql in cases.items():
        code = f'def generate_df(ds_clients, excel_files):\n    return ds_clients["music"].execute_query("{sql}")\n'
        try:
            validate_python_code(code)
            scan = "pass"
        except UnsafePythonError as e:
            scan = f"refused: {e}"
        try:
            check_sql(sql, "tsql")
            guard = "pass"
        except ReadOnlyViolation as e:
            guard = f"refused: {e}"
        try:
            check_table_scope(sql, "tsql", scope)
            table_scope = "pass"
        except TableScopeViolation as e:
            table_scope = f"refused: {e}"
        rows.append({"case": label, "sql": sql, "code_scan": scan, "sql_guard": guard,
                     "table_scope": table_scope})
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "setup"
    if cmd == "setup":
        setup()
        setup(AGENT_NO_ROUTINES, index_routines=False)
    else:
        probe()
