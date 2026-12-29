"""
Loadables: let generated `generate_df` code reuse data the caller already has.

Exposes two callables to the sandbox — `load_step(id_or_name)` and
`load_entity(id_or_name)` — each returning a pandas DataFrame.

Because generated code runs in a worker thread with no event loop and the
sandbox forbids I/O, resolution never happens lazily inside the sandbox.
Instead the pipeline:

  1. AST-scans the generated code for `load_step(...)` / `load_entity(...)`
     calls with string-literal arguments (`extract_loadable_refs`),
  2. resolves just those refs to DataFrames here (async, with access checks),
  3. hands the in-memory registry to the executor, which builds pure-lookup
     closures over it.

Scope:
  - load_step   -> the current report's default steps (Report -> Query -> Step),
                   successful only. Widget is not consulted (deprecated). In a
                   published dashboard's run, its release's copies instead
                   (Query.artifact_release_id), never the draft's steps.
  - load_entity -> published catalog entities whose data sources the caller
                   may access (user_can_access_data_source).
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, lazyload

from app.models.entity import Entity
from app.models.query import Query
from app.models.step import Step
from app.ai.context.sections.steps_section import StepItem, StepsSection


# Names recognised in generated code.
_STEP_FN = "load_step"
_ENTITY_FN = "load_entity"


# Discovery-only recency window for load_step (seconds). Deliberately a fixed
# internal default rather than an org setting — it keeps the settings UI to a
# single load_step toggle instead of an orphaned knob that only matters when the
# toggle is on. Bounds what discovery advertises; resolution is never bounded by
# it, so re-running saved code that references an older step keeps working.
STEP_DISCOVERY_MAX_AGE_SECONDS = 300


def load_step_settings(organization_settings) -> Tuple[bool, Optional[int]]:
    """Return ``(enabled, max_age_seconds)`` for load_step.

    ``enabled`` comes from the org's ``enable_load_step`` setting (default off).
    ``max_age_seconds`` is the fixed internal discovery window
    (STEP_DISCOVERY_MAX_AGE_SECONDS) — not a user-facing setting.
    """
    if organization_settings is None:
        return False, STEP_DISCOVERY_MAX_AGE_SECONDS
    try:
        cfg = organization_settings.get_config("enable_load_step")
        enabled = bool(getattr(cfg, "value", False))
    except Exception:
        enabled = False
    return enabled, STEP_DISCOVERY_MAX_AGE_SECONDS


def extract_loadable_refs(code: str) -> Tuple[List[str], List[str]]:
    """Return (step_refs, entity_refs) from string-literal calls in `code`.

    Only literal string arguments are extracted — `load_step(some_var)` is
    ignored (it cannot be pre-resolved). Duplicates are de-duplicated while
    preserving first-seen order.
    """
    step_refs: List[str] = []
    entity_refs: List[str] = []
    if not code:
        return step_refs, entity_refs
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return step_refs, entity_refs

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        fn = node.func.id
        if fn not in (_STEP_FN, _ENTITY_FN) or not node.args:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            ref = first.value
            bucket = step_refs if fn == _STEP_FN else entity_refs
            if ref not in bucket:
                bucket.append(ref)
    return step_refs, entity_refs


# How many saved queries sharing one name an error lists.
MAX_SHARED_NAMES = 8

# How many `load_entity(ref, params={...})` calls one piece of code may make.
# Each one runs the saved query, so a loop of literals cannot fan out unbounded.
MAX_ENTITY_PARAM_CALLS = 10


def entity_call_key(ref: str, params: dict) -> str:
    """Registry key of `load_entity(ref, params=...)`: the ref plus its values.

    Built the same way on both sides (resolution here, lookup in the sandbox
    closure), so the same values in another key order find the same frame."""
    import json
    return f"{ref}\x1f{json.dumps(params, sort_keys=True, default=str)}"


def _entity_call_params(node: ast.Call):
    """The `params` of a load_entity call: (present, literal dict or None).

    Taken from the `params=` keyword or a second positional argument. Only a
    literal dict can be pre-resolved; anything else is reported as present
    but not resolvable, and the closure then fails with a clear message."""
    expr = next((kw.value for kw in node.keywords if kw.arg == "params"), None)
    if expr is None and len(node.args) > 1:
        expr = node.args[1]
    if expr is None:
        return False, None
    if isinstance(expr, ast.Constant) and expr.value is None:
        return False, None
    try:
        value = ast.literal_eval(expr)
    except (ValueError, SyntaxError, TypeError):
        return True, None
    return True, (value if isinstance(value, dict) else None)


def extract_entity_calls(code: str) -> Tuple[List[str], List[Tuple[str, dict]]]:
    """Split `load_entity` calls with a literal ref into the two ways they load.

    Returns (plain_refs, param_calls): refs loaded without values (served from
    the stored snapshot) and (ref, values) pairs loaded with literal
    `params={...}` (run with those values). A ref may appear in both. Unlike
    extract_loadable_refs - which every dependency check uses and which still
    names each ref once - this is only for resolution."""
    plain: List[str] = []
    calls: List[Tuple[str, dict]] = []
    seen_keys: set = set()
    if not code:
        return plain, calls
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return plain, calls
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id != _ENTITY_FN or not node.args:
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            continue
        ref = first.value
        present, params = _entity_call_params(node)
        if not present:
            if ref not in plain:
                plain.append(ref)
        elif params is not None:
            key = entity_call_key(ref, params)
            if key not in seen_keys:
                seen_keys.add(key)
                calls.append((ref, params))
    return plain, calls


def _declared_input_params(entity) -> List[str]:
    """Names of the parameters a reader may give the saved query values for."""
    out: List[str] = []
    for p in getattr(entity, "parameters", None) or []:
        if isinstance(p, dict) and p.get("name") and p.get("source", "input") in ("input", "input_identity_default"):
            out.append(str(p["name"]))
    return out


def _snapshot_note(ref: str, entity) -> Optional[str]:
    """What a plain load of a saved query that takes values should tell the run:
    the frame is its stored snapshot, produced at a given time with the values
    of that run, and params= runs it for others."""
    names = _declared_input_params(entity)
    if not names:
        return None
    when = getattr(entity, "last_refreshed_at", None)
    when_txt = when.strftime("%Y-%m-%d %H:%M UTC") if when else "an unknown time"
    example = ", ".join(f'"{n}": ...' for n in names)
    return (
        f"NOTE load_entity({ref!r}): this is the saved query's stored snapshot from "
        f"{when_txt}, produced with the parameter values of that run - not the values "
        f"this code filters for. It takes parameters ({', '.join(names)}); to run it for "
        f"the values you need, call load_entity({ref!r}, params={{{example}}})."
    )


def grid_to_df(data) -> pd.DataFrame:
    """Reconstruct a DataFrame from a stored `{rows, columns}` grid.

    Column order follows `columns[*].field` when present; any unexpected
    columns are appended after the known ones.
    """
    if not isinstance(data, dict):
        return pd.DataFrame()
    rows = data.get("rows") or []
    df = pd.DataFrame(rows)
    cols = data.get("columns") or []
    fields = [c.get("field") for c in cols if isinstance(c, dict) and c.get("field")]
    if fields and not df.empty:
        present = [f for f in fields if f in df.columns]
        if present:
            extra = [c for c in df.columns if c not in present]
            df = df[present + extra]
    return df


class ViewerLoadables(dict):
    """Only rows freshly read under an active connection policy can enter protected runs."""
    def __init__(self, resolved):
        super().__init__(steps=resolved.get("steps", {}), entities=resolved.get("entities", {}),
                         notes=resolved.get("notes", {}))
        self.protected_entities = resolved.get("protected_entities", {})
        self.errors = list(resolved.get("errors") or [])
        # The saved queries the code reads, for the query editor to name.
        self.saved_queries = list(resolved.get("saved_queries") or [])


async def resolve_loadables_for_code(
    db: AsyncSession, organization, report, current_user, code: str,
    *, enable_load_step: bool = True, release=None, fresh_rows: Optional[Dict] = None,
) -> Optional[Dict]:
    """One-shot helper for non-streaming paths (step rerun / query run).

    AST-scans `code`, resolves any load_step/load_entity refs, and returns the
    `{"steps": {...}, "entities": {...}}` registry — or None when the code uses
    neither. Resolution errors are left for the in-sandbox closures to raise at
    call time (surfacing as the step's error), keeping this helper drop-in.

    `enable_load_step` gates the step half only; when off, `load_step` refs in
    saved code are not resolved (they surface as the sandbox closure's error).
    `release` scopes resolution to a published dashboard's release;
    `fresh_rows` (step id -> rows) are a refresh's not-yet-written results.
    """
    step_refs, entity_refs = extract_loadable_refs(code or "")
    if not step_refs and not entity_refs:
        return None
    plain_entity_refs, entity_calls = extract_entity_calls(code or "")
    resolver = LoadablesResolver(
        db, organization, report, current_user, enable_load_step=enable_load_step, release=release,
        fresh_rows=fresh_rows,
    )
    resolved = await resolver.resolve(step_refs, plain_entity_refs, entity_calls=entity_calls)
    return ViewerLoadables(resolved)


def _summary_has_shape(summary: Any) -> bool:
    """A step context summary carrying the discovery projection."""
    return (
        isinstance(summary, dict)
        and isinstance(summary.get("columns"), list)
        and isinstance(summary.get("row_count"), int)
        and not isinstance(summary.get("row_count"), bool)
    )


def _record_saved_query(result: Dict, entity, mode: str, *, params: Optional[dict] = None,
                        rows: Optional[int] = None, ran_at=None) -> None:
    """Note a saved query this code read, for the result card and the trace.

    ``mode``: "snapshot" (its stored rows, as of ``refreshed_at``), "live"
    (read live from the source now) or "run" (run with ``params``, as of
    ``ran_at``: now, or when the cached run for these values ran).
    Recorded only after resolution and its access checks succeed, so the
    caller already may read the saved query it names."""
    if mode == "snapshot":
        refreshed = getattr(entity, "last_refreshed_at", None)
    elif mode == "run":
        refreshed = ran_at or datetime.now(timezone.utc)
    else:
        refreshed = None
    entry = {
        "id": str(entity.id),
        "title": entity.title or "",
        "mode": mode,
        "refreshed_at": refreshed.replace(tzinfo=timezone.utc).isoformat()
        if refreshed is not None and refreshed.tzinfo is None
        else (refreshed.isoformat() if refreshed is not None else None),
        "params": params or None,
        "rows": rows,
    }
    sources = result.setdefault("saved_queries", [])
    if entry not in sources:
        sources.append(entry)


class LoadablesResolver:
    """Resolves load_step / load_entity references for a single report turn."""

    def __init__(
        self, db: AsyncSession, organization, report=None, current_user=None,
        *, enable_load_step: bool = True, step_max_age_seconds: Optional[int] = None,
        release=None, fresh_rows: Optional[Dict] = None, run_agent_ids: Optional[set] = None,
    ):
        self.db = db
        self.organization = organization
        self.report = report
        # A published dashboard's release: load_step finds its copies, not a
        # conversation's steps, and monitoring access joins the release's.
        self.release = release
        # A refresh's new rows, not written until every copy ran: what a copy
        # loads reads these, so it builds on the same refresh.
        self.fresh_rows = fresh_rows or {}
        self.current_user = current_user
        # Set where the agent is writing the code now: the agents of its run.
        # A name several saved queries share is then refused with their ids,
        # so new code names one. Saved code (None) must keep running.
        self.run_agent_ids = None if run_agent_ids is None else {str(i) for i in run_agent_ids}
        # When False, load_step is disabled: no steps are advertised for
        # discovery and none are resolved. load_entity is unaffected.
        self.enable_load_step = enable_load_step
        # Discovery-only recency bound (seconds). None/<=0 means no bound.
        # Resolution is deliberately never bounded by this, so re-running saved
        # code that references an older step keeps working.
        self.step_max_age_seconds = step_max_age_seconds

    # ------------------------------------------------------------------ #
    # Discovery (bounded) — what the prompt advertises as loadable.        #
    # ------------------------------------------------------------------ #
    async def list_for_discovery(self, *, limit: int = 25) -> Optional[StepsSection]:
        """Return a bounded `<available_steps>` section for the prompt.

        Lists the current report's successful default steps (most recent
        first, within the recency window). Resolution is not limited to this
        list — `load_step` can load any default step in the report by id or
        name. Returns None when load_step is disabled.
        """
        if not self.enable_load_step:
            return None
        from app.services.dashboard_data import release_has_company_policy
        from app.services.viewer_data_policy import report_has_company_policy
        if self.release and await release_has_company_policy(self.db, self.release):
            return None
        if self.report and await report_has_company_policy(
            self.db, self.report.id, getattr(self.report, "organization_id", None)
        ):
            return None
        steps = await self._report_default_steps(
            limit=limit, max_age_seconds=self.step_max_age_seconds, light=True
        )
        if not steps:
            return None
        # Declared parameters per query, so the planner/coder see which steps
        # are parameterized (and how) without a read_query round-trip.
        params_by_query: Dict[str, str] = {}
        query_ids = {str(step.query_id) for step in steps if getattr(step, "query_id", None)}
        if query_ids:
            from app.models.query import Query as _Query
            rows = (await self.db.execute(
                select(_Query.id, _Query.parameters).where(_Query.id.in_(query_ids))
            )).all()
            for qid, decls in rows:
                if not decls:
                    continue
                try:
                    params_by_query[str(qid)] = "; ".join(
                        f"{p.get('name')} ({p.get('type', 'string')}, {p.get('source', 'input')})"
                        for p in decls if isinstance(p, dict) and p.get("name")
                    )
                except Exception:
                    continue
        # Columns and row count come from the step's context summary (kept in
        # sync with Step.data on every write), so discovery doesn't load and
        # decrypt up to `limit` full result sets. Steps written before the
        # summary existed fall back to their data, fetched in one query.
        summaries = {str(st.id): st.context_summary_json for st in steps}
        missing = [sid for sid, sm in summaries.items() if not _summary_has_shape(sm)]
        data_by_id: Dict[str, Any] = {}
        if missing:
            rows = (await self.db.execute(select(Step.id, Step.data).where(Step.id.in_(missing)))).all()
            data_by_id = {str(sid): d for sid, d in rows}
        items: List[StepItem] = []
        for step in steps:
            summary = summaries.get(str(step.id))
            if _summary_has_shape(summary):
                columns = [c["field"] for c in summary["columns"] if isinstance(c, dict) and c.get("field")]
                row_count = summary["row_count"]
            else:
                data = data_by_id.get(str(step.id))
                data = data if isinstance(data, dict) else {}
                columns = [
                    c.get("field")
                    for c in (data.get("columns") or [])
                    if isinstance(c, dict) and c.get("field")
                ]
                info = data.get("info") or {}
                row_count = info.get("total_rows")
                if row_count is None:
                    row_count = len(data.get("rows") or [])
            items.append(
                StepItem(
                    id=str(step.id),
                    title=step.title or "",
                    slug=step.slug,
                    row_count=row_count,
                    columns=columns,
                    params=params_by_query.get(str(step.query_id)) if getattr(step, "query_id", None) else None,
                )
            )
        return StepsSection(items=items)

    # ------------------------------------------------------------------ #
    # Resolution (indexed) — the refs the generated code actually names.   #
    # ------------------------------------------------------------------ #
    async def resolve(
        self, step_refs: List[str], entity_refs: List[str],
        *, entity_calls: Optional[List[Tuple[str, dict]]] = None,
    ) -> Dict:
        """Resolve refs to DataFrames. Never raises; misses go in `errors`.

        `entity_refs` are loaded as stored (load_entity(ref)); `entity_calls`
        are (ref, values) pairs from load_entity(ref, params={...}), each run
        with its values and keyed by entity_call_key."""
        result: Dict = {"steps": {}, "entities": {}, "errors": [], "notes": {}}

        # Resolution is never bounded by the discovery recency window — a
        # reference in already-generated/saved code must resolve regardless of
        # age. The enable flag, however, disables the step half entirely.
        if step_refs and self.enable_load_step:
            steps = await self._report_default_steps()
            by_id: Dict[str, Step] = {}
            by_slug: Dict[str, Step] = {}
            by_title: Dict[str, Step] = {}
            for step in steps:
                by_id[str(step.id)] = step
                if step.slug:
                    by_slug[step.slug.lower()] = step
                title = (step.title or "").lower()
                # On title collision the most recent step wins.
                if title and (
                    title not in by_title
                    or (step.created_at or 0) > (by_title[title].created_at or 0)
                ):
                    by_title[title] = step

            for ref in step_refs:
                key = str(ref)
                step = (
                    by_id.get(key)
                    or by_slug.get(key.lower())
                    or by_title.get(key.lower())
                )
                if step is None:
                    result["errors"].append(
                        f"load_step({key!r}): no matching step in this "
                        f"{'dashboard' if self.release is not None else 'report'}. "
                        f"Available steps: {sorted({s.title for s in steps if s.title})}"
                    )
                    continue
                # Per-reader resolution: the shared snapshot may be one
                # identity's slice (identity params, declared or inherited,
                # or credential-differentiated sources). The policy hands
                # this reader their own result or withholds.
                fresh = (self.release is not None
                         and str(step.id) in self.fresh_rows)
                if fresh:
                    # This refresh just ran the step as the current runner:
                    # its rows are theirs, whoever ran the stored snapshot.
                    # Only the release's monitoring gate still applies.
                    from app.services.dashboard_data import StepDataResolution
                    from app.services.bow_source_access import can_read
                    access_ = self.release.bow_source_access
                    denied = bool(access_) and not await can_read(
                        self.db, access_, self.current_user)
                    resolution = StepDataResolution(
                        data={} if denied else self.fresh_rows[str(step.id)],
                        withheld=denied)
                elif self.release is not None:
                    from app.services.dashboard_data import resolve_release_step
                    resolution = await resolve_release_step(
                        self.db, step, await self._artifact(), self.release, self.current_user
                    )
                else:
                    from app.services.viewer_data_policy import resolve_step_data
                    resolution = await resolve_step_data(
                        self.db, step, self.report, self.current_user
                    )
                if self.release is not None:
                    # A copy waiting for its viewer's input has no rows: never
                    # hand its empty frame over as if it were its data. (Runs of
                    # the whole dashboard make the loader wait instead.)
                    from app.services.dashboard_runs import needs_input_names
                    waiting = (list((resolution.viewer_result or {}).get("needs_input") or [])
                               or needs_input_names(resolution.data))
                    if waiting:
                        result["errors"].append(
                            f"load_step({key!r}): that step waits for its viewer's input "
                            f"({', '.join(waiting)}) and has no rows yet."
                        )
                        continue
                if resolution.withheld:
                    result["errors"].append(
                        f"load_step({key!r}): its snapshot is scoped to another "
                        f"identity and is not shareable. Query the source "
                        f"directly (with the same parameters) instead."
                    )
                    continue
                data = resolution.data
                result["steps"][key] = grid_to_df(data)
                if self.release is not None:
                    # A copy's monitoring access is its release's, which
                    # resolve_release_step has already checked.
                    access = self.release.bow_source_access
                else:
                    from app.services.bow_source_access import step_access, protect_report
                    access = await step_access(self.db, step)
                    if access:
                        await protect_report(self.db, self.report.id, access)
                if access:
                    result["steps"][key].attrs["bow_source"] = access

        for ref in entity_refs or []:
            key = str(ref)
            entity, err = await self._resolve_entity(key)
            if entity is None:
                result["errors"].append(err)
                continue
            # Per-reader snapshot resolution. Identity-parameterized entities
            # resolve to the RUN USER's own slice (cached per viewer, executed
            # with their identity binding on a miss); other entities serve the
            # shared snapshot unless the credential policy withholds it.
            from app.services.entity_service import CallerTransactionLost, EntityService
            try:
                data, run_access = await EntityService().resolve_entity_data_and_access_for_user(
                    self.db, entity, self.organization, self.current_user
                )
            except CallerTransactionLost:
                # This run's own writes are gone with its transaction: it
                # cannot go on as if only this entity were missing.
                raise
            except Exception as e:
                result["errors"].append(
                    f"load_entity({key!r}): failed to resolve the caller's slice: {str(e)[:200]}"
                )
                continue
            from app.services.bow_source_access import code_reads_bow, entity_marker
            if data is None and not entity_marker(entity) and code_reads_bow(entity.code):
                result["errors"].append(
                    f"load_entity({key!r}): this saved query reads monitoring data (run "
                    f"history); its rows are never stored or shared. Run its code "
                    f"(ds_clients[\"bow\"]) in this conversation instead."
                )
                continue
            if data is None:
                result["errors"].append(
                    f"load_entity({key!r}): its cached data was materialized under "
                    f"another user's identity/credentials and is not shareable. "
                    f"Query the source tables directly instead."
                )
                continue
            result["entities"][key] = grid_to_df(data)
            if getattr(entity, "protected_read", None) and key == str(entity.id):
                result.setdefault("protected_entities", {})[key] = result["entities"][key]
            await self._mark_entity_access(result["entities"][key], entity, run_access)
            # A saved query that takes values, served as stored: the run is
            # told how old the snapshot is and how to ask for other values.
            from app.services.entity_live import is_live
            note = None if is_live(entity) else _snapshot_note(key, entity)
            if note:
                result["notes"][key] = note
            _record_saved_query(result, entity, "live" if is_live(entity) else "snapshot",
                                rows=len(result["entities"][key]))

        for ref, values in (entity_calls or [])[:MAX_ENTITY_PARAM_CALLS]:
            await self._resolve_entity_call(result, str(ref), values)
        if entity_calls and len(entity_calls) > MAX_ENTITY_PARAM_CALLS:
            result["errors"].append(
                f"load_entity(..., params=...): at most {MAX_ENTITY_PARAM_CALLS} runs with "
                f"values per code, this code makes {len(entity_calls)}. Query the source "
                f"directly for the rest."
            )

        return result

    async def _resolve_entity_call(self, result: Dict, ref: str, values: dict) -> None:
        """load_entity(ref, params=values): run the saved query with the values.

        The same no-LLM run describe_entity(params=) does - defaults <- values <-
        the reader's identity bindings, as the reader, cached per (query, reader,
        values) - so the frame answers these values, never the snapshot's."""
        key = entity_call_key(ref, values)
        entity, err = await self._resolve_entity(ref)
        if entity is None:
            result["errors"].append(err)
            return
        if self.current_user is None:
            result["errors"].append(
                f"load_entity({ref!r}, params=...): running a saved query with values "
                f"needs a signed-in user."
            )
            return
        if not _declared_input_params(entity):
            result["errors"].append(
                f"load_entity({ref!r}, params=...): this saved query declares no parameters, "
                f"so it cannot be run for other values. Load it without params, or query "
                f"the source directly."
            )
            return
        from app.ai.code_execution.query_params import ParamError
        from app.services.entity_service import CallerTransactionLost, EntityService
        try:
            run = await EntityService().run_entity_for_user(
                self.db, entity, self.organization, self.current_user, dict(values)
            )
        except CallerTransactionLost:
            raise
        except ParamError as e:
            result["errors"].append(f"load_entity({ref!r}, params=...): {str(e)[:300]}")
            return
        except Exception as e:
            result["errors"].append(
                f"load_entity({ref!r}, params=...): running the saved query failed: {str(e)[:200]}"
            )
            return
        frame = grid_to_df(run.get("data") or {})
        result["entities"][key] = frame
        _record_saved_query(result, entity, "run", params=dict(values), rows=len(frame),
                            ran_at=run.get("ran_at"))
        # Its title under the ref as written, like a plain load, so the code
        # can name it beside load_entity(ref, params=...) (entity_ref_labels).
        result.setdefault("entity_titles", {})[ref] = entity.title or ""
        if getattr(entity, "protected_read", None):
            result.setdefault("protected_entities", {})[key] = frame
        await self._mark_entity_access(frame, entity, run.get("bow_source"))

    async def _mark_entity_access(self, frame: pd.DataFrame, entity, run_access) -> None:
        """An older query's marker, or the monitoring access of the run that
        produced these rows (the query itself is never marked): whatever
        stores them is protected with it."""
        from app.services.bow_source_access import entity_marker, merge_access
        access = entity_marker(entity)
        if run_access:
            access = merge_access(access, run_access) if access else dict(run_access)
        if access:
            from app.services.bow_source_access import protect_release, protect_report
            if self.release is not None:
                await protect_release(self.db, self.release, access)
            else:
                await protect_report(self.db, getattr(self.report, "id", None), access)
            frame.attrs["bow_source"] = access

    # ------------------------------------------------------------------ #
    # Internals                                                            #
    # ------------------------------------------------------------------ #
    async def _report_default_steps(
        self, *, limit: Optional[int] = None, max_age_seconds: Optional[int] = None,
        light: bool = False,
    ) -> List[Step]:
        """Successful default steps for the report (Report -> Query -> Step),
        or for the release's copies when the resolver has one.

        `max_age_seconds` (>0) bounds by `Step.created_at` recency — used by
        discovery only. Resolution passes it as None so any step remains
        loadable by id/name regardless of age.
        """
        if self.release is not None:
            scope = Query.artifact_release_id == str(self.release.id)
        elif self.report is not None:
            scope = Query.report_id == str(self.report.id)
        else:
            return []
        stmt = (
            select(Step)
            .join(Query, Step.query_id == Query.id)
            .where(
                scope,
                Step.id == Query.default_step_id,
                Step.status == "success",
            )
            .order_by(Step.created_at.desc())
        )
        if max_age_seconds and max_age_seconds > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)
            # Step.created_at is stored naive-UTC; compare against a naive cutoff
            # to avoid tz-aware/naive mismatches across SQLite/Postgres.
            stmt = stmt.where(Step.created_at >= cutoff.replace(tzinfo=None))
        if limit:
            stmt = stmt.limit(limit)
        if light:
            # Discovery reads only scalar columns + the context summary: skip
            # the eager query/entity graph and don't load the result data.
            stmt = stmt.options(lazyload("*"), defer(Step.data))
        res = await self.db.execute(stmt)
        return list(res.scalars().all())

    async def _artifact(self):
        from app.models.artifact import Artifact
        return await self.db.get(Artifact, str(self.release.artifact_id))

    async def _resolve_entity(self, ref: str) -> Tuple[Optional[Entity], str]:
        """Find a published entity by id/slug/title/former name/fuzzy, this
        code's own agents first, then access-check it."""
        from app.services.entity_former_names import agents_in_play, resolve_entity_ref

        org_id = str(self.organization.id)
        agents = await agents_in_play(
            self.db, report_id=getattr(self.report, "id", None), release_id=getattr(self.release, "id", None))
        entity = await resolve_entity_ref(self.db, org_id, ref, with_data_sources=True, agent_ids=agents)
        if entity is None:
            return None, f"load_entity({ref!r}): no matching published entity found."
        if self.run_agent_ids is not None and str(entity.id) != ref:
            shared = await self._shared_name_error(ref, entity)
            if shared:
                return None, shared

        if entity.data_sources and self.current_user is not None:
            from app.core.permission_resolver import user_can_access_data_source

            for ds in entity.data_sources:
                if not await user_can_access_data_source(
                    self.db, str(self.current_user.id), org_id, ds
                ):
                    return None, (
                        f"load_entity({ref!r}): you do not have access to its "
                        f"data source '{getattr(ds, 'name', ds.id)}'."
                    )
        return entity, ""

    async def _shared_name_error(self, ref: str, resolved: Entity) -> Optional[str]:
        """For code being written now: why ``ref`` must be an id, or None when
        the name is clear.

        Clear means one saved query of this run's agents has the name (or, if
        they have none, one the user may use), and it is ``resolved``, the
        one the saved code will read on every rerun. Those can differ: an Auto
        conversation has no agents attached for a rerun to prefer."""
        from sqlalchemy.orm import load_only, selectinload

        from app.core.entity_scope import offered_clause
        from app.core.permission_resolver import user_can_access_data_source
        from app.services.bow_source_access import visible_entities_clause
        from app.services.entity_former_names import named

        org_id = str(self.organization.id)
        rows = (await self.db.execute(
            select(Entity)
            .options(lazyload("*"), load_only(Entity.id, Entity.title), selectinload(Entity.data_sources))
            .where(
                Entity.organization_id == org_id,
                Entity.deleted_at.is_(None),
                named(ref),
                offered_clause(Entity, getattr(self.current_user, "id", None)),
                await visible_entities_clause(self.db, org_id, self.current_user),
            )
            .order_by(Entity.created_at.asc(), Entity.id)
        )).scalars().all()

        allowed: Dict[str, bool] = {}

        async def may_use(entity) -> bool:
            for ds in entity.data_sources or []:
                if str(ds.id) not in allowed:
                    allowed[str(ds.id)] = self.current_user is None or await user_can_access_data_source(
                        self.db, str(self.current_user.id), org_id, ds)
                if not allowed[str(ds.id)]:
                    return False
            return True

        def on_this_run(entity) -> bool:
            return any(str(ds.id) in self.run_agent_ids for ds in entity.data_sources or [])

        usable = [e for e in rows if await may_use(e)]
        here = [e for e in usable if on_this_run(e)]
        if not here and on_this_run(resolved):
            return None  # found by a name it used to have
        options = here or usable
        if not options or [str(e.id) for e in options] == [str(resolved.id)]:
            return None
        listing = "; ".join(
            f"{e.title} (id={e.id}"
            + (f", agent: {', '.join(ds.name for ds in e.data_sources)}" if e.data_sources else "") + ")"
            for e in options[:MAX_SHARED_NAMES]
        )
        return (
            f"load_entity({ref!r}): this name does not identify one saved query. Use the id of the one "
            f"you mean, e.g. load_entity({str(options[0].id)!r}): {listing}"
        )
