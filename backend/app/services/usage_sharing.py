"""Sharing a published dashboard that shows an agent's usage (run history).

Run history is read by whoever manages the agents it came from
(bow_source_access.can_read). A manager may still share what they published:
people the dashboard is shared with see the published result of a chart, as
long as that chart read only who used the agent, when, how much and how it
went. A chart that read what was asked or answered (prompts, answers, code,
error text, tool arguments or results) stays with the agent's managers: that
text can quote rows that row-level security hides from the reader.

Decided from the fields each chart's queries requested, recorded while Publish
or a refresh runs them -- never from the chart's code or title. The release's
marker holds the answer: ``bow_source_access["steps"] = {step id: kind}``.
A step that is not listed is for managers only: one that read a field not on
the lists below, that did not run (a deck, a chart that kept its old rows, one
waiting for input), or whose release was published before this existed.
"""
from app.errors import AppError, ErrorCode

# What a chart read, when it may be shown to the people the dashboard is shared with.
NO_HISTORY = "none"          # no run history: the chart follows the usual reader rules
USAGE = "usage"              # shareable history, and possibly other data too
USAGE_ONLY = "usage_only"    # shareable history and nothing else

# An allow list, so a field added to the source later stays with the managers
# until someone decides otherwise.
_BOTH = {"created_at", "run_id", "report_id", "status", "outcome", "duration_ms", "day", "hour", "week",
         "agent_id", "agent_name"}
SHAREABLE_FIELDS = {
    "runs": _BOTH | {
        "completion_id", "user_message_id", "parent_run_id", "agent_ids", "agent_names",
        "user_id", "user_name", "user_email", "platform", "model", "provider", "cost_usd", "cost_is_partial",
        "tokens", "input_tokens", "output_tokens", "cache_read_tokens", "feedback_direction",
        "judge_confidence", "judge_instructions", "judge_context", "judge_status", "judge_version", "user_reaction",
        "judge_grounded", "judge_followed_instructions", "judge_right_data", "judge_asked_well",
        "judge_missing_context", "judge_issues", "harness", "tool_count", "failed_tool_count",
        "turn", "eval", "outcome_source", "error_step_count", "empty_step_count"},
    "tool_calls": _BOTH | {
        "call_id", "step_id", "step_number", "tool", "action", "attempt", "action_index", "started_at",
        "step_agent_ids", "step_agent_names", "step_connection_names"},
}


def is_shareable(dataset: str, requested, metrics) -> bool:
    """Whether a run-history query returned only fields a manager may share."""
    fields = set(requested) | {m.field for m in metrics if m.field}
    return fields <= SHAREABLE_FIELDS.get(dataset, set())


# ── recording, while a release's charts run ──────────────────────────────

def note_read(release, access) -> None:
    """A chart of `release` just read `access` (a run-history marker; None: an
    Agent List). Kept on the loaded release until classify_step takes it."""
    reads = getattr(release, "_history_reads", None)
    if reads is not None:
        reads.append(access)


def start_step(release) -> None:
    release._history_reads = []


def classify_step(release, step, kinds: dict, lookup) -> None:
    """Record in `kinds` what the step that just ran read, itself and through
    the steps it loads. Left out: for managers only."""
    from app.ai.code_execution.loadables import extract_loadable_refs
    from app.services.bow_source_access import code_reads_bow
    from app.services.client_keys import client_reach

    reads, release._history_reads = getattr(release, "_history_reads", None), None
    step_id = str(step.id)
    kinds.pop(step_id, None)
    if reads is None or (not reads and code_reads_bow(step.code)):
        return  # not recorded: unknown
    history = [a for a in reads if a is not None]
    if any(not a.get("shareable") for a in history):
        return
    step_refs = extract_loadable_refs(step.code or "")[0]
    loaded = []
    for ref in step_refs:
        dep = lookup(ref)
        kind = kinds.get(str(dep.id)) if dep is not None else None
        if kind is None:
            return
        loaded.append(kind)
    if not history and all(k == NO_HISTORY for k in loaded):
        kinds[step_id] = NO_HISTORY
        return
    reach = client_reach(step.code)
    only = (len(history) == len(reads) and "load_entity" not in step.code and not reach.other and set(reach.keys) <= {"bow"}
            and all(k == USAGE_ONLY for k in loaded))
    kinds[step_id] = USAGE_ONLY if only else USAGE


def with_kinds(access: dict | None, kinds: dict | None) -> dict | None:
    """The release marker with what its charts read; without it for None."""
    if not access:
        return access
    out = {k: v for k, v in access.items() if k != "steps"}
    return {**out, "steps": dict(kinds)} if kinds else out


# ── reading ──────────────────────────────────────────────────────────────

def _kinds(release) -> dict:
    return (getattr(release, "bow_source_access", None) or {}).get("steps") or {}


def reads_only_usage(release, step_id=None) -> bool:
    """The chart (None: every chart) holds shareable run history and nothing
    else, so the attached agents' row-level security and sign-ins say nothing
    about its rows."""
    kinds = _kinds(release)
    if step_id is not None:
        return kinds.get(str(step_id)) == USAGE_ONLY
    return False


async def all_only_usage(db, release) -> bool:
    from sqlalchemy import select

    from app.models.query import Query

    if not _kinds(release):
        return False
    ids = (await db.execute(select(Query.default_step_id).where(
        Query.artifact_release_id == str(release.id), Query.deleted_at.is_(None)))).scalars().all()
    return bool(ids) and all(i is not None and reads_only_usage(release, i) for i in ids)


async def manages_history(db, release, user) -> bool:
    """can_read of the release's run history, without the access-denied audit
    entry can_read leaves for a reader who manages no agent: being shared a
    dashboard is not an attempt at the console."""
    from app.core.console_access import has_console_access
    from app.models.organization import Organization
    from app.services.bow_source_access import TEXT_ONLY, can_read

    access = release.bow_source_access
    if not access:
        return True
    if user is None:
        return False
    if access.get(TEXT_ONLY):
        # No chart holds run history: the organization's gates alone (can_read
        # asks no console scope for it, so it leaves no audit entry either).
        return await can_read(db, access, user)
    organization = await db.get(Organization, str(release.organization_id))
    return (organization is not None and await has_console_access(db, organization, user)
            and await can_read(db, access, user))


async def _chart_ids(db, release) -> set[str]:
    from sqlalchemy import select

    from app.models.query import Query

    return {str(i) for i in (await db.execute(select(Query.default_step_id).where(
        Query.artifact_release_id == str(release.id), Query.deleted_at.is_(None),
        Query.default_step_id.is_not(None)))).scalars()}


async def shows_no_history(db, release) -> bool:
    """Every chart recorded reading no run history: only the conversation it
    was made in read some. One that recorded nothing may hold any."""
    kinds = _kinds(release)
    if not kinds or any(kind != NO_HISTORY for kind in kinds.values()):
        return False
    ids = await _chart_ids(db, release)
    return bool(ids) and ids <= set(kinds)


async def _shared_by_a_manager(db, release, user) -> bool:
    """`user` may get what the release shares: an organization member past its
    gates, while whoever's rows these are still manages the agents. A release
    that shows no history shares none, so whose rows these are does not
    matter: anyone who may refresh it can, without closing it to its readers."""
    from fastapi import HTTPException

    from app.core.permission_resolver import assert_principal_belongs_to_org
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.bow_source_access import can_read
    from app.settings.config import settings

    if user is None or not _kinds(release):
        return False
    organization = await db.get(Organization, str(release.organization_id))
    if organization is None or getattr(organization, "withhold_unverified_company_content", False) is True:
        return False
    if not user.is_verified and settings.bow_config.features.verify_emails:
        return False
    try:
        await assert_principal_belongs_to_org(db, user, organization.id)
    except HTTPException:
        return False
    if await shows_no_history(db, release):
        return True
    runner_id = getattr(release, "run_by", None) or release.published_by
    runner = await db.get(User, str(runner_id)) if runner_id else None
    # Not as the rows' owner: sharing them on takes managing the agents still.
    return runner is not None and await can_read(db, release.bow_source_access, runner, check_revision=False)


async def rows_are_theirs(db, release, user) -> bool:
    """The published rows are `user`'s own run, which they keep reading after
    they stop managing the agents (can_read's author)."""
    from app.services.bow_source_access import can_read

    runner_id = getattr(release, "run_by", None) or release.published_by
    if user is None or not runner_id or str(runner_id) != str(user.id):
        return False
    return await can_read(db, release.bow_source_access, user, owner_id=runner_id)


async def can_open(db, release, user) -> bool:
    """Whether the release's run history lets `user` open it; its visibility
    is asked separately (dashboard_access.check_visibility)."""
    return (await rows_are_theirs(db, release, user) or await manages_history(db, release, user)
            or await _shared_by_a_manager(db, release, user))


async def assert_open(db, release, user) -> None:
    if not await can_open(db, release, user):
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)


async def step_readable(db, release, step_id, user) -> bool:
    """Whether the history in one chart may reach `user`; the usual reader
    rules still apply to it after this."""
    if (not release.bow_source_access or await rows_are_theirs(db, release, user)
            or await manages_history(db, release, user)):
        return True
    return str(step_id) in _kinds(release) and await _shared_by_a_manager(db, release, user)


async def runnable_step_ids(db, release, user, step_ids) -> set:
    """The charts `user` may run as themselves: a reader who does not manage
    the agents sees the published result of a usage chart and never runs it."""
    ids = {str(i) for i in step_ids}
    if not release.bow_source_access or await manages_history(db, release, user):
        return ids
    kinds = _kinds(release)
    return {i for i in ids if kinds.get(i) == NO_HISTORY}


async def sharing_notice(db, release) -> dict | None:
    """What the share window says about run history: whose, and whether the
    people it is shared with see all, some or none of the charts."""
    from sqlalchemy import select

    from app.models.data_source import DataSource

    access = getattr(release, "bow_source_access", None)
    if not access:
        return None
    if await shows_no_history(db, release):
        return None  # its conversation read run history, the dashboard shows none
    ids = await _chart_ids(db, release)
    shown = ids & set(_kinds(release))
    scope = access.get("scope_ids") or []
    names = (await db.execute(select(DataSource.name).where(DataSource.id.in_(scope))
                              .order_by(DataSource.name))).scalars().all() if scope else []
    return {"agents": [n for n in names if n], "viewers_see": "all" if shown and shown == ids else
            "some" if shown else "none"}
