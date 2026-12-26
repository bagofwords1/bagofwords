"""A delegated-source fork must only ever gain what the FORKER could run.

`fork_report` deliberately creates these forks empty — no rows (they are the
creator's slice) and no SQL (the share withholds it from a reader who may have
no access). `hydrate_fork` is what fills them back in, so it is the single
place where the creator's queries can become the forker's. Everything here
pins that boundary: rows reach a step only via a successful run under the
forker's own credentials; code reaches it via such a run, or via one that broke
while reaching only clients the forker holds (so a rerun can repair it); any
other failure leaves the step with neither code nor rows; and a forker who
could run nothing is left with no fork at all.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.fork_service import ForkService


class _Session:
    """Enough AsyncSession for hydrate_fork, recording what it was asked to do."""

    def __init__(self, report, user, org, steps=None):
        # hydrate_fork opens a session for setup, one per step, and one to
        # settle — each reloads the fork, forker and org. Answer by table, not
        # by call order, so the stub fits any number of sessions.
        self._by_table = {"reports": report, "users": user, "organizations": org}
        self.sessions_opened = 0
        self.steps = steps or {}
        self.deleted = []
        self.rollbacks = 0
        self.commits = 0
        self.writes = []

    async def execute(self, stmt=None, *_a, **_k):
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        if getattr(stmt, "is_select", False):
            value = next((v for t, v in self._by_table.items() if f"FROM {t}" in sql), None)
        else:
            # Every non-SELECT is a write hydrate_fork issued; keep its SQL so
            # tests can assert what was settled.
            value = None
            self.writes.append(sql)
        result = MagicMock()
        result.unique.return_value = result
        result.scalar_one_or_none.return_value = value
        return result

    def settled(self, table: str, status: str) -> list:
        """UPDATEs against `table` that set status=`status`."""
        return [w for w in self.writes
                if w.startswith(f"UPDATE {table} ") and f"status='{status}'" in w]

    async def get(self, _model, ident):
        return self.steps.get(str(ident))

    async def delete(self, obj):
        self.deleted.append(obj)

    async def commit(self):
        self.commits += 1
        # Position marker, so a test can assert WHICH commit a write rode on.
        self.writes.append("-- commit --")

    async def rollback(self):
        self.rollbacks += 1

    async def __aenter__(self):
        self.sessions_opened += 1
        return self

    async def __aexit__(self, *_):
        return False


def _report():
    r = MagicMock()
    r.id = "fork-1"
    r.organization_id = "org-1"
    r.data_sources = []
    return r


async def _run_hydration(session, rerun_side_effect, pending, with_client=False,
                         client_fails=False):
    """Drive hydrate_fork against `session`, stubbing everything external.

    `with_client=True` gives the forker a usable client on one source — the
    difference between "this query broke" and "this identity has no access to
    the source at all", which is what decides whether the fork is retired.
    """
    svc = ForkService()
    rerun = AsyncMock(side_effect=rerun_side_effect)
    # `client_fails` is a source that WAS tried and yielded no client — the
    # absence of access itself, as opposed to there being no source to try.
    agents = [MagicMock()] if (with_client or client_fails) else []
    clients = {"agent:conn": MagicMock()} if with_client else {}
    construct = (AsyncMock(side_effect=Exception("403 forbidden")) if client_fails
                 else AsyncMock(return_value=clients))
    with patch("app.dependencies.async_session_maker", return_value=session), \
         patch("app.services.step_service.StepService.rerun_step", rerun), \
         patch("app.ai.tools.implementations.agent_focus_common.resolve_run_agents",
               AsyncMock(return_value=agents)), \
         patch("app.services.data_source_service.DataSourceService.construct_clients",
               construct), \
         patch("app.services.thumbnail_service.ThumbnailService.regenerate_for_report",
               AsyncMock(return_value=None)) as thumb:
        out = await svc.hydrate_fork(
            fork_id="fork-1", user_id="u-1", organization_id="org-1",
            pending_code=pending,
        )
    return out, rerun, thumb


@pytest.mark.asyncio
async def test_refusal_and_broken_query_get_different_reasons():
    """A recognised provider refusal is owed a plain "no access"; a query that
    broke for any other reason must NOT be told that — a forker WITH access got
    "no access" on a query whose parameters the fork had dropped (KeyError).
    Neither ever relays the provider's text, which can name the refused model."""
    from app.services.access_errors import NO_ACCESS_REASON

    report, user, org = _report(), SimpleNamespace(id="u-1"), MagicMock()
    org.get_settings = AsyncMock(return_value=None)
    session = _Session(report, user, org)

    async def _rerun(db, step_id, **kwargs):
        if step_id == "refused":
            raise RuntimeError('DAX query failed: HTTP 401 {"model":"shared_orders"}')
        if step_id == "broken":
            raise KeyError("depot")
        return MagicMock()

    out, _, _ = await _run_hydration(
        session, _rerun, {"ok": "a", "refused": "b", "broken": "c"},
    )
    assert out == {"succeeded": 1, "failed": 2, "deleted": False}

    errors = session.settled("steps", "error")
    refused = next(w for w in errors if "'refused'" in w)
    broke = next(w for w in errors if "'broken'" in w)
    assert NO_ACCESS_REASON in refused and "'broken'" not in refused
    assert "failed when it was run for you" in broke
    assert "credentials" not in broke and "do not have access" not in broke
    for w in errors:
        assert "shared_orders" not in w and "HTTP 401" not in w


@pytest.mark.asyncio
async def test_no_usable_client_still_retires_the_fork():
    """The primary retire case, and why it cannot be judged on the exception.

    A forker with no usable identity has no entry under the source's
    `ds_clients` key, so step code fails with a KeyError — which no
    provider-status check recognises. What proves the absence of access is that
    a source WAS tried and yielded no client at all, so that is what is tested
    here, not the shape of the error each query raised.
    """
    report, user, org = _report(), SimpleNamespace(id="u-1"), MagicMock()
    org.get_settings = AsyncMock(return_value=None)
    session = _Session(report, user, org)

    async def _rerun(db, step_id, **kwargs):
        raise KeyError("agent:conn")

    with patch("app.services.report_service.ReportService.archive_report",
               AsyncMock()) as archive:
        out, _, _ = await _run_hydration(
            session, _rerun, {"s1": "a"}, client_fails=True,
        )

    assert out["deleted"] is True, out
    archive.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_query_that_broke_under_the_forkers_own_client_keeps_its_code():
    """A broken query must stay repairable. Dropping its code left a chart
    with nothing for a rerun to run — dead on arrival — for a forker who
    demonstrably holds the source. It keeps its code and the real cause.

    Neither of its neighbours gains code: a refusal keeps the "no access"
    wording, and a client the forker does NOT hold fails with a KeyError
    exactly like a missing parameter — so the client keys decide, not the
    exception."""
    from app.services.access_errors import NO_ACCESS_REASON

    report, user, org = _report(), SimpleNamespace(id="u-1"), MagicMock()
    org.get_settings = AsyncMock(return_value=None)
    session = _Session(report, user, org)

    held = 'df = ds_clients["agent:conn"].execute_query(params["depot"])'
    not_held = 'df = ds_clients["other:conn"].execute_query("EVALUATE secret_orders")'
    refused_code = 'df = ds_clients["agent:conn"].execute_query("EVALUATE refused_model")'

    from app.ai.code_execution.sandbox.runner import SandboxExecutionError

    # What the default (subprocess) sandbox relays for user code's KeyError:
    # the type name and repr(key).
    async def _rerun(db, step_id, **kwargs):
        if step_id == "broken":
            raise SandboxExecutionError("KeyError", "'depot'")
        if step_id == "missing":
            raise SandboxExecutionError("KeyError", "'other:conn'")
        raise RuntimeError('DAX query failed: HTTP 403 {"model":"refused_model"}')

    with patch("app.services.report_service.ReportService.archive_report",
               AsyncMock()) as archive:
        out, _, _ = await _run_hydration(
            session, _rerun,
            {"broken": held, "missing": not_held, "refused": refused_code},
            with_client=True,
        )

    assert out == {"succeeded": 0, "failed": 3, "deleted": False}
    archive.assert_not_awaited()
    errors = session.settled("steps", "error")
    broken = next(w for w in errors if "'broken'" in w)
    missing = next(w for w in errors if "'missing'" in w)
    refused = next(w for w in errors if "'refused'" in w)

    assert 'ds_clients["agent:conn"]' in broken, "the repairable step lost its code"
    assert "depot" in broken and "not copied into your fork" not in broken

    assert "code=" not in missing and "secret_orders" not in missing
    assert "failed when it was run for you" in missing

    assert "code=" not in refused and "refused_model" not in refused
    assert NO_ACCESS_REASON in refused


@pytest.mark.asyncio
@pytest.mark.parametrize("driver_error", [
    'permission denied for table orders',
    "SQL compilation error: Object 'ORDERS' does not exist or not authorized.",
    "403 Access Denied: Table proj:sales.orders: User does not have permission",
])
async def test_a_refusal_the_source_words_its_own_way_keeps_no_code(driver_error):
    """The forker holds the client, but their own login lacks a grant and the
    driver says so in words the access check does not know. Only a failure
    that is positively a parameter problem keeps the code; this one keeps
    neither the SQL nor the source's error text."""
    report, user, org = _report(), SimpleNamespace(id="u-1"), MagicMock()
    org.get_settings = AsyncMock(return_value=None)
    session = _Session(report, user, org)
    code = 'def generate_df(ds_clients, excel_files):\n    return ds_clients["agent:conn"].execute_query("SELECT * FROM orders")\n'

    async def _rerun(db, step_id, **kwargs):
        raise RuntimeError(driver_error)

    with patch("app.services.report_service.ReportService.archive_report", AsyncMock()):
        out, _, _ = await _run_hydration(session, _rerun, {"s1": code}, with_client=True)

    assert out["failed"] == 1
    settled = "\n".join(session.settled("steps", "error"))
    assert settled, "the failed step was not settled"
    assert "code=" not in settled and "SELECT * FROM orders" not in settled
    assert driver_error not in settled


@pytest.mark.asyncio
async def test_a_parameter_error_under_the_forkers_own_client_keeps_its_code():
    from app.ai.code_execution.query_params import ParamError

    report, user, org = _report(), SimpleNamespace(id="u-1"), MagicMock()
    org.get_settings = AsyncMock(return_value=None)
    session = _Session(report, user, org)
    code = 'df = ds_clients["agent:conn"].execute_query("x WHERE y = :year", params={})'

    async def _rerun(db, step_id, **kwargs):
        raise ParamError("SQL uses parameter placeholder(s) with no value: year")

    with patch("app.services.report_service.ReportService.archive_report", AsyncMock()):
        await _run_hydration(session, _rerun, {"s1": code}, with_client=True)

    (settled,) = session.settled("steps", "error")
    assert 'ds_clients["agent:conn"]' in settled


_HELD_KEY_MISSING_PARAM = """
def generate_df(ds_clients, excel_files, params):
    return ds_clients["agent:conn"].execute_query(params["depot"])
"""
_UNHELD_CLIENT_BY_GLOBAL = """
def generate_df(ds_clients, excel_files):
    ds_clients["agent:conn"]
    return db_clients["Secret:pg"].execute_query("select 1")
"""


@pytest.mark.parametrize("mode", ["subprocess", "inprocess"])
@pytest.mark.parametrize("code, keeps", [(_HELD_KEY_MISSING_PARAM, True), (_UNHELD_CLIENT_BY_GLOBAL, False)])
def test_what_the_executor_raises_decides_whether_a_failed_run_keeps_its_code(monkeypatch, mode, code, keeps):
    """Run for real in each sandbox mode: a missing parameter keeps the code;
    a client the forker does not hold, reached through the `db_clients`
    global, keeps none -- whichever way the KeyError arrives."""
    import pandas as pd

    from app.ai.code_execution.code_execution import StreamingCodeExecutor
    from app.services.fork_service import _failure_keeps_code

    monkeypatch.setenv("BOW_CODE_SANDBOX", mode)
    if mode == "inprocess":
        # In-process mode runs only in a development environment.
        monkeypatch.setenv("ENVIRONMENT", "development")

    class _Held:
        def execute_query(self, *a, **k):
            return pd.DataFrame({"a": [1]})

    clients = {"agent:conn": _Held()}
    with pytest.raises(Exception) as raised:
        StreamingCodeExecutor(organization_settings=None).execute_code(
            code=code, ds_clients=clients, excel_files=[], params={})
    assert _failure_keeps_code(raised.value, code, clients) is keeps, repr(raised.value)


# ── rerun_step's own half of the contract ───────────────────────────────────


@pytest.mark.asyncio
async def test_code_override_is_committed_only_when_the_run_succeeds():
    """rerun_step assigns the override onto the step and lets the single commit
    at the end persist code and data together. An execution failure raises
    BEFORE that commit, so the step keeps neither — which is what lets fork
    hydration hand it code the forker has not yet proven they may run."""
    from app.services.step_service import StepService

    svc = StepService()
    svc._step_param_specs = MagicMock(return_value=[])
    svc._resolve_step_params = AsyncMock(return_value={})

    async def _run(committed_code):
        step = SimpleNamespace(
            id="s1", code="", applied_params=None, data=None,
        )
        report = SimpleNamespace(id="r1", organization_id="org-1")
        svc._load_step_for_rerun = AsyncMock(return_value=(step, report))
        db = MagicMock()
        db.execute = AsyncMock()
        db.scalar = AsyncMock(return_value=None)
        db.commit = AsyncMock(side_effect=lambda: committed_code.append(step.code))
        db.refresh = AsyncMock()
        return step, db

    # Success → the code is on the step when the commit runs.
    committed = []
    step, db = await _run(committed)
    svc._execute_step_code = AsyncMock(return_value={"rows": [{"a": 1}]})
    with patch("app.schemas.step_schema.StepSchema.from_orm", MagicMock()):
        await svc.rerun_step(db, "s1", current_user=SimpleNamespace(id="u"),
                             code_override="SELECT 1")
    assert committed == ["SELECT 1"]
    assert step.data == {"rows": [{"a": 1}]}

    # Failure → raises before the commit, so nothing is persisted.
    committed = []
    step, db = await _run(committed)
    svc._execute_step_code = AsyncMock(side_effect=RuntimeError("no access"))
    with pytest.raises(RuntimeError, match="no access"):
        await svc.rerun_step(db, "s1", current_user=SimpleNamespace(id="u"),
                             code_override="SELECT 1")
    assert committed == [], "a failed run committed the overridden code"
    db.commit.assert_not_awaited()
