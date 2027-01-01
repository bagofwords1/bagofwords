"""A bounded sync facade over the authenticated async BOW service."""
import asyncio
from contextlib import asynccontextmanager


class BowInfrastructureError(RuntimeError):
    """An execution failure that generated code cannot repair."""
    terminal_execution_error = True


@asynccontextmanager
async def _writer_guard(lock):
    if lock is None:
        yield
    else:
        async with lock:
            yield


from app.schemas.bow_source_schema import BowQuery, SOURCE_ID


# Wording for the AI where a key's screen help is ambiguous to it. The screen
# keeps its own help (fields.py); this only changes what the model reads.
_AI_HELP = {
    "status": "the RUN's own status: did the run itself finish or crash. On tool_calls it still filters by run "
              "and returns every call of those runs",
    "tool.status": "did the call itself fail. A call whose result is an error body still reads success here",
    "tools.failed": "calls of the run whose tool.status is error",
    "tool.output": "text in what the call returned: its result summary, and for calls that created no data step "
                   "(MCP, search, read and other tools) its FULL result. Use it for a message a tool returned, e.g. "
                   "tool:execute_mcp tool.output:\"not found\". Results of data steps are not searched (use "
                   "tool.error), nor memory calls",
    "tool.outcome": "what the call returned, decided from its FULL result when it finished (not from output_preview, "
                    "which is only a summary): error = it threw or its result said it failed (error status or code, "
                    "isError, success:false...), empty = no rows, ok = result checked and fine. Trust it for counts; "
                    "to read one call's full result request the output column for that call (call_id:<id>). "
                    "Re-running tools cannot check history",
}

_GLOSSARY = """Words users say, and the query that means them (the organization's own instructions override these):
- "failed", "errors", "broke" (of calls or steps) -> tool.outcome:error. It counts calls that threw AND calls that
  returned an error body; tool.status:error counts only the first kind, so it undercounts.
- "returned nothing", "empty", "0 rows", "no results" -> tool.outcome:empty.
- "failed or empty", "didn't work" -> tool.outcome:(error OR empty).
- a run/conversation that "failed" or "didn't answer" -> outcome:unanswered (or outcome:partial for half-answered);
  status:error only means the run crashed.
- "bad", "wrong" or "low quality" answers -> judge_checks with judge.status:confirmed, keeping the rows where problem is
  true: each has its cause, quote and suggested_fix. judge.issue: names the kind of problem; user.reaction:corrects =
  the user said the answer was wrong. judge_status empty = not judged yet or judged before this judge; not_scored =
  the run failed or no model could judge it. Never count either as good.
- "sub-agent", "agent" a call used -> agent:"Name" keeps the runs that drew on that agent, or made a call on it
  (failed calls included). On tool_calls it keeps all the calls of those runs, so to count per sub-agent group by
  the step_agent_names column (the agents each call itself used), exploded; a call with an empty list is
  "unattributed": count it as such, never drop it (e.g. with isin). The connection (database, warehouse, MCP
  server...) a call read is in step_connection_names; one agent can hold several connections.
- a folder ("the agents in folder X", "folder X") -> folder:"X": runs started in that folder or a subfolder, or
  that drew on an agent inside it. Never list the folder's agents with agent:"A" OR agent:"B" instead.
- "fallback" -> within one run, a call with tool.outcome error/empty followed by a later call (higher step_number)
  that got data from another tool, agent or connection. List tool_calls for those runs with run_id, step_number,
  tool, outcome, step_agent_names, step_connection_names and read the order; there is no fallback key.
  (action_index restarts with each planner decision: never order a run by it.)
- "MCP calls" -> tool:execute_mcp. Every MCP tool the agent sees as mcp__<server>__<tool> is recorded as
  execute_mcp; the server is in step_connection_names and the remote tool name in args_preview. A user
  naming a system or source by name means the connection: match it in step_connection_names, case-insensitively.
- one specific conversation, order, customer or value -> query it (tool.args:<value>, or the run's prompt text)
  and answer from its rows; never guess whether it was counted.
- an id the user pastes (from the Trace, a link, a file name) -> use the key when you know what it is:
  run_id:<id>, report_id:<id>, completion_id:<id> (the reply OR the user message: a run has both, in the columns
  completion_id = the reply and user_message_id = the user's message; the id matches if it equals either), call_id:<id> (tool execution
  id), step_id:<id>. Unsure: put the bare id in query; a bare id matches every one of those, and also a file or object id inside a call's
  arguments or result summary. On tool_calls a call's id returns that call; a run's id returns all its calls.
- a message the user says a tool returned ("Object not found", "query failed", a code) -> search it:
  tool:execute_mcp tool.output:"<message>" (several: tool.output:("<a>" OR "<b>")). It matches inside each
  call's full result, so count and group the calls it returns; never filter output_preview in pandas instead.
- what a call returned (the MCP message, the error text, the rows) -> request columns ["call_id","tool","outcome",
  "output"] with call_id:<id> (or run_id:<id>, up to 50 calls). output is the full result as the Trace shows it;
  output_preview is only the first 500 characters of a summary."""

_REPORTING = """When answering from this source:
- End with one line: "Based on: <time window>, <N runs or calls matched>, <query used>".
- A query error names the bad key or value and often a suggestion: fix the query and run it again; never drop the
  filter, answer without it, or guess.
- 0 rows comes with a note on what was searched. Answer from it (the window, the conversations searched); never
  claim an id or record does not exist, is "in another layer" or "not indexed".
- Count what the user asked about (calls vs runs) and say which one you counted.
- Counts come from the query, never from reading rows: put every condition in query (tool.outcome:, tool.output:,
  tool:, agent:, folder:) so the server returns only the calls that match; then count in code (len, value_counts on
  step_agent_names exploded, groupby). Request only the columns the count needs, not output. Never decide per row
  whether a call failed by reading output or output_preview.
  Example, failed or empty MCP calls per sub-agent: query 'tool:execute_mcp (tool.outcome:(error OR empty) OR
  tool.output:("<text the user named>"))', columns ["call_id","run_id","step_agent_names"], then explode and count."""


def query_reference() -> str:
    """Every query key, from the grammar itself (fields.py), plus the
    glossary and reporting rules. Generated so a new key is described the
    day it exists."""
    from app.services.diagnosis import fields as F
    lines = ["Query keys (key:value; space = AND, OR, NOT, parentheses, quotes; numbers take <, >, >=, <=; "
             "durations like 30s; dates like -7d). tool.* keys in one AND group match the SAME call."]
    for entity, title in ((F.RUN, "Run keys"), (F.TOOL, "Call keys")):
        lines.append(f"{title}:")
        for f in F.FIELDS:
            if f.entity != entity:
                continue
            help_text = _AI_HELP.get(f.name, f.help)
            values = f" ({' | '.join(f.values)})" if f.values else ""
            aliases = f" [also {', '.join(f.aliases)}]" if f.aliases else ""
            lines.append(f"- {f.name}{values}{aliases}: {help_text}")
    lines.append("Row-only columns (request in columns; no group_by/metrics): runs: answer (the reply text), "
                 "judge_reasoning, judge_issues, instructions_loaded; judge_checks: question, why, quote, suggested_fix; tool_calls: step_agent_names, step_agent_ids, step_connection_names, step_number (position in the run, 1 = first), code, "
                 "output (full result; only with call_id:/run_id:/step_id: in query). "
                 "Also on runs: outcome, outcome_source (judge | rules), error_step_count, empty_step_count, "
                 "parent_run_id; on tool_calls: outcome, action_index (within one planner decision), started_at (calls come in run order).")
    lines.append(_GLOSSARY)
    lines.append(_REPORTING)
    return "\n".join(lines)


def _validate_request(request):
    """BowQuery, with a validation error said in the request's own terms:
    which key is wrong and which keys exist, instead of pydantic's report."""
    from pydantic import ValidationError
    try:
        return BowQuery.model_validate(request)
    except ValidationError as exc:
        extra = [".".join(str(p) for p in e["loc"]) for e in exc.errors() if e.get("type") == "extra_forbidden"]
        if not extra:
            raise
        allowed = ", ".join(sorted(f.alias or n for n, f in BowQuery.model_fields.items()))
        raise ValueError(f"Unknown request key(s): {', '.join(extra)}. The request takes only: {allowed}. "
                         "Descriptions such as table_description go on the returned DataFrame, not in the "
                         "request.") from None


class BowClient:
    _manages_query_deadline = True
    relative_date_hint = "BOW: time_range={'relative':'7d'} is resolved on each execution; do not freeze today's date."
    description = '''BOW internal training data. Use ONLY execute_query with a Python dict (never SQL).
Example: ds_clients["bow"].execute_query({"dataset":"runs", "query":"tool:create_data tool.status:error", "time_range":{"relative":"7d"}}).
Datasets: runs (one row/run), tool_calls (one row/call), judge_checks (one row per question the judge answered about a
run, with its verdict, cause and suggested fix), artifacts (one row/published dashboard, organization admins only;
its own rules are in the bow.artifacts table description). For runs, tool_calls and judge_checks, query uses the Diagnosis grammar: status:error, feedback:negative,
judge.issue:not_grounded, judge.status:confirmed, judge.confidence:<3, agent:"Name", tool:create_data tool.status:error, table:customers, tool.args:region.
Bare words search the prompt and error messages only; a bare id (uuid) searches the ids (see the id entry below).
columns selects fields; omit it for defaults. Select only relevant columns, not the entire schema catalog.
tool_calls has code: the code of the step the call created (create_data), not in the defaults. Request it explicitly,
e.g. "columns":["call_id","run_id","tool","status","error","code"]; it is the step's current code, a row column only
(no group_by/metrics), and empty for calls that created no step or whose rows you may not see.
For one row per run use agent_ids/agent_names arrays, never agent_id/agent_name (those expand runs per agent).
Agent filters use actual names: agent:"sap-bo" is exact, agent:sap* matches a name prefix. Push filters into query, not pandas.
group_by and metrics aggregate all matching rows on the server:
{"dataset":"runs","group_by":["day","status"],"metrics":[{"op":"count","name":"runs"}]}.
Metrics: count (no field), count_distinct, sum, avg (field required); each needs a unique name.
sort=[{"field":"cost_usd","direction":"desc"}]; limit means explicitly requested top-N, not pagination.
Use columns from the supplied schema. Agent arrays are agent_ids/agent_names; agent_id or agent_name expands a run per agent,
so grouped agent counts are not additive. tool_calls queries apply positive tool filters to the returned calls.
Time bounds: relative hours/days, or timezone-aware start/end, maximum 366 days, default 30d.
Always state the time window in the table description and answer, especially for zero matches.
If asked for all history without a time window, request 366d and disclose that supported window.
10,000 rows / 1,000 aggregate groups maximum; aggregate or narrow on overflow. Unknown cost remains null.
Permissions are enforced by the service and cannot be supplied or changed by code. Results are saved as normal data tables.
The current conversation (current_report_id) is excluded unless query names it at the top level: "report_id:<current_report_id>" or "run_id:<id>".'''

    @classmethod
    def description_for(cls, report_id):
        text = f"{cls.description}\n{query_reference()}"
        return f"{text}\ncurrent_report_id: {report_id}" if report_id else text

    def __init__(self, session_factory, loop, organization_id, user_id, report_id, writer_db, writer_lock=None,
                 allow_history=True, release_id=None, record=True):
        self._factory, self._loop = session_factory, loop
        self._organization_id, self._user_id, self._report_id = organization_id, user_id, report_id
        self.description = self.description_for(report_id)
        # A published dashboard's release: its access is checked and extended
        # instead of a conversation's; report_id is then the dashboard's source
        # conversation, kept out of the results as a conversation keeps itself out.
        self._release_id = release_id
        self._bow_client_key = "bow"
        self._bow_source_id = SOURCE_ID
        self._bow_data_source_name = "BOW"
        self._bow_connection_query_timeout = 30
        self._bow_access = None
        self._writer_db, self._writer_lock = writer_db, writer_lock
        self._tasks = set()
        # runs / tool_calls require training or MCP context (plus saved BOW reports);
        # Agent List datasets are available wherever the client is installed.
        self._allow_history = allow_history
        # record=False: a saved query's run. Its rows go to the runner alone,
        # so no conversation or release is marked with their access.
        self._record = record

    def execute_query(self, request):
        parsed = _validate_request(request)
        future = asyncio.run_coroutine_threadsafe(self._execute(parsed), self._loop)
        # One deadline, owned by the async operation. Completion includes session
        # cleanup; the generic wrapper must not abandon a second timeout thread.
        return future.result()

    async def _cancel_pending(self):
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _execute(self, request):
        from app.models.organization import Organization
        from app.models.user import User
        from app.services.bow_source_service import BowSourceService
        from app.services.bow_source_access import (assert_read, assert_read_report, merge_access,
                                                    protect_release, protect_report)
        from app.models.artifact_release import ArtifactRelease
        from sqlalchemy import select
        from sqlalchemy.exc import OperationalError
        task = asyncio.current_task()
        self._tasks.add(task)
        try:
            async with asyncio.timeout(self._bow_connection_query_timeout):
                # This session only reads. Close it before using the coordinated
                # writer, so no cross-session write waits on the agent's transaction.
                async with self._factory() as db:
                    user = await db.get(User, self._user_id)
                    org = await db.get(Organization, self._organization_id)
                    if not user or not org:
                        raise ValueError("BOW execution requires an authenticated organization member")
                    if request.dataset == "list":
                        # Agent Lists: access follows the owning agent and is
                        # re-checked here on every execution (incl. refresh).
                        from app.services.agent_lists.bow_lists import query_list
                        df = await query_list(db, org, user, request)
                        if self._release_id:
                            from app.services.usage_sharing import note_read
                            async with _writer_guard(self._writer_lock):
                                note_read(await self._writer_db.get(ArtifactRelease, self._release_id), None)
                        return df
                    if not self._allow_history:
                        raise PermissionError(
                            "BOW run history (runs/tool_calls) requires an authorized training or MCP context"
                            if self._record else
                            "This saved query reads monitoring data (run history). Running it needs manage "
                            "access on at least one agent, or organization console access.")
                    if self._release_id:
                        # Shared rows: the runner must still manage what they
                        # came from, their own run or not.
                        await assert_read(db, await db.scalar(select(ArtifactRelease.bow_source_access).where(
                            ArtifactRelease.id == self._release_id)), user)
                    else:
                        await assert_read_report(db, self._report_id, user)
                    df = await BowSourceService().query(db, org, user, request, exclude_report_id=self._report_id)
                    access = dict(df.attrs["bow_source"])
                if not self._record:
                    self._bow_access = merge_access(self._bow_access, access)
                    return df
                # Persist before returning rows (including generated-code stdout).
                # The same lock/session used by agent tool events is the only writer.
                async with _writer_guard(self._writer_lock):
                    if self._release_id:
                        release = await self._writer_db.get(ArtifactRelease, self._release_id)
                        await protect_release(self._writer_db, release, access)
                    else:
                        await protect_report(self._writer_db, self._report_id, access)
                self._bow_access = merge_access(self._bow_access, access)
                return df
        except TimeoutError as exc:
            raise BowInfrastructureError("BOW query timed out; execution was cancelled. Try again after the database is available.") from exc
        except OperationalError as exc:
            raise BowInfrastructureError("BOW database is busy or unavailable; the query could not complete. Try again shortly.") from exc
        finally:
            self._tasks.discard(task)


async def install_bow_client(db, organization, user, report, clients, *, mode=None, allow_saved=True, writer_lock=None,
                             release=None, include_bow_history=False, record=True):
    """Used by initial execution and every saved-query runner; no cached grants.
    `release`: a published dashboard's run, scoped to its release instead of a
    conversation. `record=False` with no report: a saved query run by `user`,
    whose access is resolved now and marks nothing; a runner without console
    access still gets the client (Agent Lists), and asking it for run history
    answers why it is refused."""
    from app.core.console_access import training_history_scope as resolve_console_scope
    from app.services.bow_source_access import report_access
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlalchemy import inspect
    state = inspect(organization, raiseerr=False)
    if state is not None and "withhold_unverified_company_content" in state.unloaded:
        await db.refresh(organization, ["withhold_unverified_company_content"])
    if getattr(organization, "withhold_unverified_company_content", False) is True:
        return
    if user is None or organization is None:
        return
    if not record and report is None and release is None:
        try:
            await resolve_console_scope(db, organization, user)
            history = True
        except Exception:
            history = False
        clients["bow"] = BowClient(async_sessionmaker(db.bind, expire_on_commit=False), asyncio.get_running_loop(),
                                   str(organization.id), str(user.id), None, db, writer_lock,
                                   allow_history=history, record=False)
        return
    if release is not None:
        saved = release.bow_source_access
    else:
        saved = await report_access(db, getattr(report, "id", None))
    history = (mode or getattr(report, "mode", None)) == "training" or include_bow_history or bool(saved and allow_saved)
    if history:
        try:
            await resolve_console_scope(db, organization, user)
        except Exception:
            history = False
    has_lists = False
    try:
        from app.services.agent_lists.bow_lists import release_has_lists, report_has_lists
        has_lists = await (release_has_lists(db, release, user, organization) if release is not None
                           else report_has_lists(db, report, user, organization))
    except Exception:
        has_lists = False
    if not history and not has_lists:
        return
    if release is not None:
        from app.models.artifact import Artifact
        artifact = await db.get(Artifact, str(release.artifact_id))
        report_id = str(artifact.report_id) if artifact is not None and artifact.report_id else None
    else:
        report_id = str(report.id)
    clients["bow"] = BowClient(async_sessionmaker(db.bind, expire_on_commit=False), asyncio.get_running_loop(), str(organization.id), str(user.id), report_id, db, writer_lock, allow_history=history,
                               release_id=str(release.id) if release is not None else None)


MONITORING_HINT = (
    "<monitoring_access>This user can review how the AI and its agents performed: past conversations "
    "and runs, failed or empty tool calls, errors, feedback, response quality, cost. That history is "
    "readable only in Training mode, not in this chat. When they ask about it, say so in one sentence "
    "and suggest starting a conversation in Training mode. Do not query builtin:bow here and do not "
    "answer it from memory or from this conversation alone.</monitoring_access>"
)


def _training_enabled(settings) -> bool:
    """The org's ``enable_training_mode`` flag, read as report_service's gate
    reads it (unset = off). ``settings``: an OrganizationSettings."""
    if not settings:
        return False
    flag = settings.get_config("enable_training_mode")
    if flag is None:
        return False
    value = flag.value if hasattr(flag, "value") else (flag.get("value") if isinstance(flag, dict) else None)
    return value is not False


async def monitoring_hint(db, organization, user, mode, clients, settings) -> "str | None":
    """One context line for a regular chat whose user could read run history
    in Training mode: where that data is, so the AI points there instead of
    guessing. Nothing is exposed and nothing is granted — the same rule that
    gates the data (console scope) decides whether the line appears."""
    from app.core.console_access import has_console_access
    if mode not in (None, "chat") or user is None or organization is None:
        return None
    bow = clients.get("bow") if isinstance(clients, dict) else None
    if bow is not None and getattr(bow, "_allow_history", False):
        return None
    try:
        if not _training_enabled(settings) or not await has_console_access(db, organization, user):
            return None
    except Exception:
        return None
    return MONITORING_HINT
