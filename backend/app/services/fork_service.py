"""
Service for forking reports.

Creates a new report from an existing published/shared report, duplicating
queries, visualizations, widgets, and artifacts with proper ID remapping.
Generates an AI summary of the original conversation as the first message.
"""

import uuid
from datetime import datetime, timedelta
from typing import Optional, Dict, List, Any, NamedTuple, Tuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.report import Report
from app.models.completion import Completion
from app.models.query import Query
from app.services.dashboard_copy import Placement, copy_query_rows, load_step_closure, remap_ids
from app.models.widget import Widget
from app.models.artifact import ArtifactVersion
from app.models.data_source import DataSource
from app.models.user import User
# aliased: the local variable `new_artifact` below is the row, not the factory
from app.services.artifact_service import ArtifactService, new_artifact as new_artifact_row
from app.settings.logging_config import get_logger

logger = get_logger(__name__)

artifact_service = ArtifactService()

# Step status for a fork step that hydrate_fork has not run yet.
FORK_PENDING_STATUS = "pending"

# A pending step whose HEARTBEAT stopped this long ago is not being hydrated
# any more — the worker that owned the detached task restarted or crashed
# mid-run. Past it the fork is treated as settled, so the page stops waiting
# and refresh-on-view is no longer held off. Because hydration touches its
# remaining pending steps as it goes, this bounds the gap BETWEEN two steps,
# not the length of the whole pass: a fork with hundreds of slow queries keeps
# reporting itself alive, while a dead worker is still noticed within it.
#
# The report page derives its own poll cap from this value (see
# FORK_HYDRATION_MAX_POLLS in pages/reports/[id]/index.vue) so the client never
# gives up while the server still calls the fork hydrating.
FORK_HYDRATION_STALE_SECONDS = 300


def _reaches_only_usable_clients(code: str, clients: dict) -> bool:
    """True when every client the code reaches is one the forker holds.

    Decides whether a failed hydration run may keep its code. A forker with no
    usable identity for a source has no client under its key, so the run fails
    with a KeyError — the same exception a missing parameter raises, so the
    exception cannot tell "no access" from "the query broke". The keys the code
    names can (client_keys.literal_client_keys, the rule the viewer policy
    reads sources by). Fails closed: code naming no client, or reaching
    `ds_clients` in any form other than a literal key (a computed key, an
    alias, `.items()`), counts as NOT reaching only usable clients.
    """
    from app.services.client_keys import literal_client_keys, with_former_keys

    keys = literal_client_keys(code)
    if not keys:
        return False
    # A key spelled with a former name reaches its client too (the run adds
    # those keys the same way).
    clients = with_former_keys(clients)
    return all(k in clients for k in keys)


def _failure_keeps_code(error: BaseException, code: str, clients: dict) -> bool:
    """Whether a hydration run that failed may write its code into the fork.

    Only when the failure is positively a parameter problem -- a ParamError,
    or a KeyError for a name that is not a client key (params["depot"]) -- and
    every client the code reaches is one the forker holds
    (_reaches_only_usable_clients). Anything else keeps no code: a driver
    refusing the forker's own login words it its own way ("permission denied
    for table ...", "does not exist or not authorized", "Access Denied"), so
    an unrecognised failure is not taken for a broken query.
    """
    from app.ai.code_execution.query_params import ParamError

    if not _reaches_only_usable_clients(code, clients):
        return False
    if isinstance(error, ParamError):
        return True
    missing = _missing_key(error)
    if not isinstance(missing, str):
        return False
    from app.services.client_keys import literal_client_keys, with_former_keys

    return missing not in with_former_keys(clients) and missing not in (literal_client_keys(code) or [])


def _missing_key(error: BaseException):
    """The key a KeyError names, raised in this process or relayed by the
    subprocess sandbox (SandboxExecutionError with exc_type "KeyError" and
    repr(key) as its message); None for anything else, or a relayed message
    that does not read back as a Python literal."""
    if isinstance(error, KeyError):
        return error.args[0] if error.args else None
    if getattr(error, "exc_type", None) == "KeyError":
        import ast

        try:
            return ast.literal_eval(str(getattr(error, "message", "")))
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return None
    return None


class ForkEligibility:
    def __init__(self, can_fork: bool, reason: Optional[str] = None):
        self.can_fork = can_fork
        self.reason = reason

    def to_dict(self):
        return {"can_fork": self.can_fork, "reason": self.reason}


class DuplicatedAssets(NamedTuple):
    widget_id_map: Dict[str, str]
    query_id_map: Dict[str, str]
    viz_id_map: Dict[str, str]
    # One per dashboard of the conversation (see _artifacts_to_copy).
    artifacts: List[ArtifactVersion]
    # {new_step_id: source code} for steps whose code was deliberately NOT
    # written into the fork (delegated sources). The hydration pass runs each
    # under the forker's own credentials and writes the code back only where
    # that succeeded. Empty for system-only forks, which copy code as before.
    pending_code: Dict[str, str] = {}
    # True when the fork was withheld the creator's thumbnail but has no
    # hydration pass queued to draw its own — RLS-only forks, which copy their
    # rows but not the creator's picture of them.
    needs_thumbnail: bool = False


async def identity_steps(db, steps) -> frozenset:
    """Ids of `steps` holding one identity's slice through identity
    parameters (their own or what they load) -- identity_taint's rule, the
    one the reader's page withholds by."""
    from app.services.identity_taint import step_identity_scope

    tainted = set()
    for step in steps:
        if (await step_identity_scope(db, step))[0]:
            tainted.add(str(step.id))
    return frozenset(tainted)


def make_step_overrides(user_scoped: bool, strict_source: bool, tainted_step_ids=frozenset()):
    """Fork's data policy for each copied step (a conversation's Fork, and a
    published dashboard's, phase 7): what of the creator's step the forker
    may receive. See ForkService._duplicate_assets for the two flags.
    `tainted_step_ids` (identity_steps) are steps whose rows are one
    identity's slice through identity parameters -- over a shared
    connection, so neither flag catches them -- and are never copied
    either: the reader's page withholds them, so a fork must too."""
    from app.services.viewer_data_policy import redact_applied_params

    def step_overrides(old_step, old_query) -> dict:
        # Only a step hydration will actually run may be marked
        # pending. A user-scoped step with no code to re-run is never
        # entered into pending_code, so hydrate_fork would never settle
        # it: 'pending' would stick until the staleness cutoff, holding
        # the page on its spinner and refresh-on-view off the report
        # for five minutes (and if EVERY step were blank, hydration is
        # not even spawned, so nothing would settle it at all). Such a
        # step has nothing to withhold either — there is no code and no
        # rows to copy — so it goes straight to its terminal status.
        will_hydrate = user_scoped and bool((old_step.code or "").strip())
        return dict(  # noqa: C408  (keyword form keeps the per-field comments readable)
            # A delegated-source step arrives empty and is filled in by
            # hydrate_fork. 'pending' (never used by steps otherwise) is
            # what marks it as not yet run for this forker: the report
            # page waits on it instead of rendering an empty dashboard,
            # and refresh-on-view stays off it so the queries do not run
            # twice. Hydration moves it to 'success' or 'error'.
            status=FORK_PENDING_STATUS if will_hydrate else old_step.status,
            status_reason=None if user_scoped else old_step.status_reason,
            # prompt rides with `code`: same authorship, and the share
            # never exposes it at all. (Empty on every row today.)
            prompt="" if user_scoped else old_step.prompt,
            code="" if user_scoped else old_step.code,
            # Strict-mode (user-scoped) data is credential-differentiated
            # to the source owner — never copy it into the fork; the
            # forker runs it under their own credentials. System-only
            # data is shared by definition, so copy it as-is.
            data={} if strict_source or str(old_step.id) in tainted_step_ids else old_step.data,
            # applied_params is the filter state the dashboard was
            # built with — the year, the branch, the agent the creator
            # had selected. It is carried for EVERY source, snapshot or
            # not, because the forker's first run replays it:
            # hydrate_fork → rerun_step resolves the step's params from
            # `stored=step.applied_params`, and with nothing stored the
            # copied code ran under the declared defaults instead.
            # For a dashboard whose filters carry no default that is a
            # run the creator never made — an empty year, an empty
            # period — and code that had only ever executed with a
            # value set takes a path that was never exercised. In the
            # field that path built DAX against a table the semantic
            # model does not have, so every query of a delegated fork
            # failed and the forker landed on an empty dashboard,
            # labelled as a credentials problem, although the same user
            # ran the same queries on the source report fine.
            #
            # Deliberately NOT gated on whether the read path would
            # serve this forker a snapshot (a successful viewer run of
            # their own). Forking is usually the first thing a reader
            # does on a shared page, before any run of theirs exists;
            # gating on it left exactly those forks on the defaults.
            #
            # Identity-sourced values are stripped on the way (the same
            # boundary redact_applied_params draws for a reader): those
            # name the creator, not the data, and rerun_step re-derives
            # them for the forker anyway. What remains is the filter
            # selection — the dashboard's own state, which the shared
            # page already shows a reader — never rows.
            applied_params=redact_applied_params(
                old_step.applied_params, old_query.parameters,
                withheld=False,
            ),
            context_summary_json=None,
        )

    return step_overrides


class ForkService:
    """Handles forking a published/shared report into a user's workspace."""

    async def check_eligibility(
        self,
        db: AsyncSession,
        report: Report,
        user: Optional[User],
    ) -> ForkEligibility:
        """Check if a user can fork a given report."""
        if user is None:
            return ForkEligibility(False, "not_logged_in")

        # Check org-level allow_forks setting
        from app.models.organization_settings import OrganizationSettings
        settings_result = await db.execute(
            select(OrganizationSettings).where(
                OrganizationSettings.organization_id == report.organization_id
            )
        )
        org_settings = settings_result.scalar_one_or_none()
        if org_settings:
            allow_forks = org_settings.get_config("allow_forks")
            if allow_forks is not None:
                val = allow_forks.value if hasattr(allow_forks, 'value') else allow_forks
                if not val:
                    return ForkEligibility(False, "forks_disabled")

        from app.models.membership import Membership
        membership_result = await db.execute(
            select(Membership.organization_id).where(
                Membership.user_id == user.id,
                Membership.deleted_at.is_(None),
            )
        )
        user_org_ids = {str(row[0]) for row in membership_result.all()}
        if str(report.organization_id) not in user_org_ids:
            return ForkEligibility(False, "different_org")

        # NOTE: delegated (user_required) sources are deliberately NOT blocked
        # here any more.
        #
        # The block dates from the first version of forking, where the fork did
        # not copy the creator's step at all — it pointed at it
        # (`default_step_id=old_query.default_step_id  # shared step reference`).
        # Forking a delegated report then handed the forker the creator's own
        # materialized rows, and refusing the fork was the only thing standing
        # in the way.
        #
        # That was fixed in "Gate all step.data readers via one accessor" (July
        # 2026), which gave the fork its own step row with `data={}` for exactly
        # these sources — keyed on the same `auth_policy != 'system_only'` test
        # this block used. From then on the block guarded a leak that could no
        # longer happen, while still making every OAuth/OBO source permanently
        # un-forkable, including for users who had signed in and could read it.
        #
        # What replaces it is behavioural rather than categorical: the fork is
        # created with no rows and no SQL, and `hydrate_fork` restores each
        # query only where the forker's OWN credentials could run it. A forker
        # who cannot run anything ends up with no fork at all. Authorization
        # itself is unchanged and still enforced below by
        # `user_can_access_data_source` — auth_policy only ever described HOW a
        # connection authenticates, never who is entitled to it.

        # Check user has access to all data sources: the attached ones, or for
        # a report with none attached (it runs on the organization's sources),
        # the organization sources its code reaches by client key. Only those:
        # a source's name in a comment, a column or a string is not a reach.
        # What keeps a source's rows and code from the forker is the copy rule
        # in _duplicate_assets (no rows over RLS or per-user sources, no code
        # over per-user ones, with every source counted when the code reaches
        # its clients another way), not this check; refusing for every source
        # in the organization would block forking such reports org-wide.
        from app.core.permission_resolver import user_can_access_data_source
        sources = list(report.data_sources)
        if not sources:
            from app.services.viewer_data_policy import org_sources_keyed_in_code, report_reached_codes
            named = await org_sources_keyed_in_code(
                db, report.organization_id, await report_reached_codes(db, str(report.id)))
            if named:
                sources = (await db.execute(
                    select(DataSource).where(DataSource.id.in_(named))
                )).scalars().all()
        for ds in sources:
            if ds.is_public:
                continue
            if not await user_can_access_data_source(
                db, str(user.id), str(ds.organization_id), ds
            ):
                return ForkEligibility(False, "no_data_source_access")

        return ForkEligibility(True)

    async def fork_report(
        self,
        db: AsyncSession,
        report_id: str,
        user: User,
        title: Optional[str] = None,
        organization=None,
    ) -> Report:
        """Fork a report, creating a new report with duplicated assets.

        ``organization`` is the organization the request acts in (the one its
        permission was checked against); the fork is created in the report's
        organization, so the two must be the same.
        """
        # 1. Load original report with all relationships
        result = await db.execute(
            select(Report)
            .options(
                selectinload(Report.user),
                selectinload(Report.data_sources).selectinload(DataSource.connections),
                selectinload(Report.widgets).selectinload(Widget.steps),
                selectinload(Report.queries).selectinload(Query.visualizations),
                selectinload(Report.queries).selectinload(Query.default_step),
                selectinload(Report.completions),
            )
            .where(Report.id == report_id)
        )
        original = result.unique().scalar_one_or_none()
        if not original:
            raise HTTPException(status_code=404, detail="Report not found")
        if organization is not None and str(original.organization_id) != str(organization.id):
            raise HTTPException(status_code=404, detail="Report not found")

        # Must be published, have conversation sharing enabled, or live in a
        # project the forking user can view — project collaborators are
        # read-only on member reports, and fork is their edit path.
        if original.status != "published" and not original.conversation_share_enabled:
            project_fork_ok = False
            if getattr(original, "project_id", None):
                from app.models.project import Project
                from app.services.project_service import project_service
                prow = await db.execute(
                    select(Project).where(
                        Project.id == original.project_id,
                        Project.deleted_at.is_(None),
                    )
                )
                proj = prow.scalar_one_or_none()
                project_fork_ok = proj is not None and await project_service.user_can_view_project(db, user, proj)
            if not project_fork_ok:
                raise HTTPException(status_code=403, detail="Report is not available for forking")

        from app.services.folder_service import can_read_folder_output, record_output_scope
        if not await can_read_folder_output(db, original, user):
            raise HTTPException(403, detail="Report unavailable")
        from app.services.report_lifecycle import assert_live
        assert_live(original)
        # Check eligibility
        eligibility = await self.check_eligibility(db, original, user)
        if not eligibility.can_fork:
            raise HTTPException(status_code=403, detail=f"Cannot fork: {eligibility.reason}")

        # 2. Create new report
        fork_title = title or f"Fork of {original.title}"
        new_report = Report(
            title=fork_title,
            slug=f"fork-{uuid.uuid4().hex[:8]}",
            status="draft",
            report_type="regular",
            mode=getattr(original, "mode", "chat"),
            theme_name=original.theme_name,
            theme_overrides=original.theme_overrides,
            user_id=str(user.id),
            organization_id=str(original.organization_id),
            forked_from_id=str(original.id),
        )
        from app.models.report import report_folder_ids
        new_report.set_scope_folders(report_folder_ids(original))
        db.add(new_report)
        await db.flush()

        from app.models.report import folder_report_sources as sources
        original_ids = list(await db.scalars(select(sources.c.agent_id).where(sources.c.report_id == original.id)))
        await record_output_scope(db, new_report.id, original_ids)
        from sqlalchemy import literal
        from app.models.report import folder_report_knowledge as knowledge
        await db.execute(knowledge.insert().from_select(
            ["report_id", "folder_id", "kind", "item_id"],
            select(literal(new_report.id), knowledge.c.folder_id, knowledge.c.kind, knowledge.c.item_id)
            .where(knowledge.c.report_id == original.id)))

        # 3. Link data sources
        from app.models.report_data_source_association import report_data_source_association
        for ds in original.data_sources:
            await db.execute(
                report_data_source_association.insert().values(
                    report_id=str(new_report.id),
                    data_source_id=str(ds.id),
                )
            )

        # 4. Duplicate all assets: widgets, queries, visualizations, artifact
        assets = await self._duplicate_assets(db, original, new_report, user)

        # 5. Generate fork summary completion
        await self._create_fork_summary(
            db, original, new_report, user,
            assets.query_id_map, assets.viz_id_map, assets.artifacts,
        )

        await db.commit()
        await db.refresh(new_report)

        # Handed to the caller rather than acted on here: hydration runs
        # detached from this request (and this session), so the route owns
        # spawning it. Empty for system-only forks, which are complete already.
        new_report.pending_code = assets.pending_code
        # An RLS-only fork has no hydration pass to regenerate its thumbnail
        # (see the copy policy in _copy_assets), so it is asked for separately.
        new_report.needs_thumbnail = assets.needs_thumbnail
        return new_report

    async def is_hydrating(self, db: AsyncSession, report_id: str) -> bool:
        """Is hydrate_fork still due to fill this fork in?

        True while any of the report's steps is still FORK_PENDING_STATUS —
        a status only fork creation sets, so ordinary reports can never read as
        hydrating. Steps untouched for longer than FORK_HYDRATION_STALE_SECONDS
        do not count: their task died with its worker, and without the cutoff
        the page would wait forever and refresh-on-view would stay held off.

        The cutoff reads ``updated_at``, not ``created_at``, because hydration
        heartbeats its still-pending steps as it works (see ``hydrate_fork``).
        Against ``created_at`` the window was a fixed budget for the WHOLE
        pass, so a hydration that legitimately ran long — many queries, or a
        slow provider — read as dead while it was still working: the page
        stopped waiting, and refresh-on-view stopped skipping and re-ran the
        very same steps as the owner, concurrently with the live pass.

        The one answer to "is the fork ready?" — the report page polls it
        before rendering, and refresh-on-view consults it so the queries are
        not run a second time underneath the hydration pass.
        """
        from sqlalchemy import func
        from app.models.step import Step

        cutoff = datetime.utcnow() - timedelta(seconds=FORK_HYDRATION_STALE_SECONDS)
        pending = (await db.execute(
            select(func.count(Step.id))
            .select_from(Step)
            .join(Query, Query.default_step_id == Step.id)
            .where(
                Query.report_id == str(report_id),
                Step.status == FORK_PENDING_STATUS,
                Step.updated_at >= cutoff,
            )
        )).scalar() or 0
        return pending > 0

    async def hydrate_fork(
        self,
        fork_id: str,
        user_id: str,
        organization_id: str,
        pending_code: Dict[str, str],
        retire: bool = True,
    ) -> dict:
        """Run a delegated-source fork's queries as the forker, then keep what worked.

        `retire` False (collab01): a dashboard editor's own copy of someone
        else's charts -- run again as the editor the same way, but never
        retired, and worded as their copy rather than a fork: the
        conversation is where they edit the dashboard.

        A fork of a `user_required` source is created empty: no rows (they are
        the creator's slice) and no SQL (the share withholds it from a reader
        with no access). This restores both — but only per step, and only from
        the forker's OWN run, so nothing the source owner could see crosses
        over on the strength of the fork alone. Rows come only from a run that
        succeeded. Code comes from a run that succeeded, or from one that broke
        while every client it reaches was the forker's own and the provider
        refused nothing: that forker holds the source, so the step keeps its
        code and real cause and a rerun can repair it.

        Runs detached from the request, on its own session: the caller has
        already returned the fork id and the user is on the page. Failures are
        per step and never raise — the fork keeps the charts that ran and marks
        the rest with why they did not.

        When NOTHING ran, the forker has no access to the source at all: the
        fork would be a shell of empty charts with no way to fill it, so it is
        retired rather than left behind.

        Known limit: "the run succeeded" proves the forker can execute the
        code, which equals access to the source only because step code reaches
        its source through its client (`ds_clients["<agent>:<connection>"]`),
        and a forker with no usable identity has no client under that key — so
        the lookup raises. Code that wrapped the lookup AND its only query in a
        blanket `except` returning an empty frame would "succeed" without
        access and have its SQL written back. No such step existed when this
        was written (all 144 steps in a live install index the client outside
        any try; the four that catch at all retry the same source or wrap a
        secondary query), but it is behaviour of generated code, not a guarantee
        this function enforces.
        """
        from sqlalchemy import update

        from app.dependencies import async_session_maker
        from app.models.organization import Organization
        from app.models.step import Step
        from app.services.step_service import StepService

        step_service = StepService()

        succeeded: list[str] = []
        failed: list[str] = []
        # The subset of `failed` the provider refused outright — told apart
        # from a query that broke (see access_errors) so each gets the right
        # message on the step.
        refused: set[str] = set()
        # The subset of `failed` that broke under the forker's own clients:
        # {step_id: real cause}. These keep their code (see the docstring).
        repairable: Dict[str, str] = {}

        async def _load(db):
            """The fork, its forker and org — loaded fresh in whichever session
            is about to use them (see the per-step loop below)."""
            report = (await db.execute(
                select(Report)
                .options(
                    selectinload(Report.data_sources).selectinload(DataSource.connections),
                    selectinload(Report.files),
                )
                .where(Report.id == str(fork_id))
            )).unique().scalar_one_or_none()
            user = (await db.execute(select(User).where(User.id == str(user_id)))).scalar_one_or_none()
            organization = (await db.execute(
                select(Organization).where(Organization.id == str(organization_id))
            )).scalar_one_or_none()
            return report, user, organization

        async with async_session_maker() as db:
            report, user, organization = await _load(db)
            if report is None or user is None:
                logger.warning("Fork hydration: report %s or user %s is gone", fork_id, user_id)
                return {"succeeded": 0, "failed": 0, "deleted": False}

            # Clients are per data source, not per step: constructing them
            # resolves credentials and, for some drivers, pays a connection
            # handshake. They hold provider tokens, not database state, so one
            # set serves every step's session below. A source whose client
            # cannot be built at all fails its steps, which is the correct
            # outcome — that IS "no access".
            db_clients = {}
            # Did we ATTEMPT any source, and end up with nothing usable? That
            # is the codebase's primary "no access" signal — step code reaches
            # its source through `ds_clients[...]`, so a forker with no usable
            # identity has no client under that key and the lookup raises a
            # KeyError, which no provider-status check would ever recognise.
            # Distinguished from "there were no sources to try", which says
            # nothing about access.
            sources_attempted = 0
            try:
                from app.services.data_source_service import DataSourceService
                from app.ai.tools.implementations.agent_focus_common import resolve_run_agents

                ds_service = DataSourceService()
                for data_source in await resolve_run_agents(db, organization, user, report):
                    sources_attempted += 1
                    try:
                        db_clients.update(
                            await ds_service.construct_clients(db, data_source, current_user=user)
                        )
                    except Exception as e:
                        logger.info(
                            "Fork hydration: no client for data source %s as user %s: %s",
                            data_source.id, user_id, e,
                        )
            except Exception:
                logger.warning("Fork hydration: client setup failed for %s", fork_id, exc_info=True)

        # One session PER STEP. A failed step must be rolled back — rerun_step
        # assigned its code onto the step in memory, and letting a later commit
        # flush it would write SQL onto a step whose run failed. But a rollback
        # expires every object in its session, and on an async session touching
        # an expired object raises (MissingGreenlet) instead of reloading. With
        # one shared session, the first refused query therefore took down every
        # query after it: a forker with access to half a dashboard got "could
        # not be run" on that half too, nothing counted as succeeded, and the
        # fork was archived as if they had no access at all. (Commits never hit
        # this — expire_on_commit is off — which is why success-then-failure
        # worked and only failure-then-anything broke.) Separate sessions share
        # no state, so a failure cannot reach the next step.
        pending_ids = [str(i) for i in (pending_code or {})]

        async def _heartbeat(remaining: list[str]) -> None:
            """Mark the steps this pass still owes as alive.

            `is_hydrating` ages a pending step out after
            FORK_HYDRATION_STALE_SECONDS so a fork orphaned by a dead worker
            cannot wait forever. Without this touch that window was a budget
            for the whole pass, and a hydration slower than it — a big
            dashboard, or a provider having a bad day — was declared dead while
            still running: the page dropped its spinner onto a half-empty
            dashboard, and refresh-on-view started the same queries again as
            the owner, underneath the pass still writing them.

            Its own session, committed immediately, so a later per-step
            rollback cannot take the heartbeat with it.
            """
            if not remaining:
                return
            try:
                async with async_session_maker() as hdb:
                    await hdb.execute(
                        update(Step)
                        .where(
                            Step.id.in_(remaining),
                            Step.status == FORK_PENDING_STATUS,
                        )
                        .values(updated_at=datetime.utcnow())
                    )
                    await hdb.commit()
            except Exception:
                # A missed beat only risks an early "settled"; never fail the
                # hydration over it.
                logger.debug("Fork hydration: heartbeat failed for %s", fork_id, exc_info=True)

        for position, (step_id, code) in enumerate((pending_code or {}).items()):
            await _heartbeat(pending_ids[position:])
            async with async_session_maker() as sdb:
                report, user, organization = await _load(sdb)
                if report is None or user is None:
                    failed.append(step_id)
                    continue
                org_settings = await organization.get_settings(sdb) if organization else None
                try:
                    await step_service.rerun_step(
                        sdb, step_id, current_user=user, report=report,
                        db_clients=db_clients, organization=organization,
                        organization_settings=org_settings,
                        code_override=code,
                    )
                    # Settled now, not with the rest at the end: a later step
                    # of this pass may load_step it, and the loader reads
                    # successful steps only (the pass runs prerequisites first).
                    await sdb.execute(
                        update(Step).where(Step.id == str(step_id), Step.status == FORK_PENDING_STATUS)
                        .values(status="success", status_reason=None))
                    await sdb.commit()
                    succeeded.append(step_id)
                except Exception as e:
                    # Discard the in-memory code assignment — the step keeps
                    # neither code nor rows (see above). Only the settle below
                    # may write the code back, for a `repairable` step.
                    await sdb.rollback()
                    failed.append(step_id)
                    from app.services.access_errors import is_access_denied
                    if is_access_denied(e):
                        refused.add(step_id)
                    elif _failure_keeps_code(e, code, db_clients):
                        # Same wording a viewer's own failed run gets
                        # (StepService.run_step_to_user_result).
                        repairable[step_id] = str(e)[:2000] or e.__class__.__name__
                    # Logged with the real cause — the one place it is kept, for
                    # telling an access failure from a broken query afterwards.
                    logger.info(
                        "Fork hydration: step %s failed for user %s: %s: %s",
                        step_id, user_id, type(e).__name__, e,
                    )

        async with async_session_maker() as db:
            report, user, organization = await _load(db)
            # Settle every step this pass owned, in one statement per outcome
            # (per step for the repairable ones, whose code and cause differ).
            #
            # A step that could not run keeps empty data; its reason says why,
            # so the dashboard explains the empty chart. "No access" is claimed
            # only for a recognised provider refusal: a forker WITH access once
            # got it on a parameterized query that failed only because the
            # fork had dropped its parameters.
            if succeeded:
                await db.execute(
                    update(Step)
                    .where(Step.id.in_([str(i) for i in succeeded]))
                    .values(status="success", status_reason=None)
                )
            # Three outcomes:
            #   - A provider refusal (HTTP 401/403, PowerBIEntityNotFound) is
            #     recognisable, and the forker is owed a plain "no access" for
            #     it. No code: the share withheld it from this reader.
            #   - A query that broke under the forker's own clients (see
            #     `repairable`) keeps its code and its real cause, so a rerun
            #     can repair it — without the code a rerun had nothing to run.
            #     The cause may quote tables; the code it came from is the
            #     forker's now anyway.
            #   - Any other breakage — above all a client the forker does not
            #     hold, which surfaces as a KeyError, not a refusal — keeps no
            #     code, and gets the neutral wording rather than a false claim
            #     about permissions. Its text is never surfaced: it can quote
            #     table and model names, the detail the code was kept back to
            #     protect.
            from app.services.access_errors import NO_ACCESS_REASON

            broke = [str(i) for i in failed if i not in refused]
            if refused:
                await db.execute(
                    update(Step)
                    .where(Step.id.in_([str(i) for i in refused]))
                    .values(status="error", status_reason=NO_ACCESS_REASON)
                )
            for step_id, reason in repairable.items():
                await db.execute(
                    update(Step)
                    .where(Step.id == str(step_id))
                    .values(status="error", status_reason=reason, code=pending_code[step_id])
                )
            withheld = [i for i in broke if i not in repairable]
            if withheld:
                await db.execute(
                    update(Step)
                    .where(Step.id.in_(withheld))
                    .values(
                        status="error",
                        # Not a credentials verdict: the forker's client was
                        # built and the provider answered with something other
                        # than a refusal. Say that, or a forker with full access
                        # reads "credentials" and goes looking for a sign-in
                        # problem that does not exist.
                        status_reason=(
                            "This query failed when it was run for you, so it was "
                            "not copied into your fork. If it runs on the source "
                            "report, fork it again."
                        ) if retire else (
                            "This query failed when it was run with your credentials. "
                            "Ask the agent to fix it, or check your access to its data source."
                        ),
                    )
                )
            if succeeded:
                # This run IS the fork's first refresh. Stamping it is what
                # keeps the page's refresh-on-view from running every query a
                # second time the moment the dashboard mounts — its staleness
                # gate reads last_run_at, and a fork is created with none.
                await db.execute(
                    update(Report)
                    .where(Report.id == str(fork_id))
                    .values(last_run_at=datetime.utcnow())
                )
            # Retire the fork only where "no access" is actually established.
            # Two ways it is:
            #
            #   1. No usable client for any source that WAS tried. Step code
            #      reaches its source through `ds_clients[...]`, so an identity
            #      with no client has no key to look up and fails with a
            #      KeyError — not a provider status, which is why this cannot be
            #      judged from the exceptions alone. The primary case.
            #   2. Every failure was a recognised provider refusal.
            #
            # Anything else keeps the fork. `failed` catches EVERY exception, so
            # a provider timeout or a query that simply broke used to land here
            # too — and retiring on those told the forker "none of its queries
            # could be run with your credentials" (an affirmative claim about
            # their permissions that the failure never supported) and destroyed
            # the fork for what may have been a thirty-second blip, with no way
            # back: nothing un-archives a report. The refused/broke split is
            # already drawn above for the per-step message; it is honoured here
            # too, so a fork whose queries merely broke is kept with each step
            # carrying its own reason and the forker can retry, not re-fork.
            no_usable_identity = sources_attempted > 0 and not db_clients
            nothing_ran = (
                retire
                and not succeeded
                and bool(failed)
                and (no_usable_identity or (bool(refused) and not broke))
            )
            if nothing_ran:
                # Archived in the SAME commit that settles the steps. Split
                # across two commits, a status poll landing between them sees
                # no pending step and calls the fork ready, then loads a report
                # still reading 'draft' — and the page renders the empty
                # dashboard instead of the "nothing ran" explanation, which is
                # the one outcome this branch exists to prevent. archive_report
                # below still runs, for the scheduled prompts and the audit
                # entry; setting the status twice is harmless, and doing it
                # here means a failure inside it cannot leave the fork live.
                await db.execute(
                    update(Report)
                    .where(Report.id == str(fork_id))
                    .values(status="archived")
                )
            await db.commit()

            if nothing_ran:
                # Retired exactly the way a user's own delete retires a report
                # (status='archived', scheduled prompts cleared, audited) —
                # never a hard delete. Reports have no ORM delete cascade, so
                # `db.delete` makes SQLAlchemy null out the children's
                # report_id, which the NOT NULL constraints refuse (the fork's
                # summary completion is the first to trip it). Inside a detached
                # task that raise would just be logged, leaving the empty fork
                # in place — the one outcome this branch exists to prevent.
                from app.services.report_service import ReportService

                await ReportService().archive_report(db, str(fork_id), user, organization)
                logger.info(
                    "Fork hydration: retired fork %s — user %s could run none of its %d queries",
                    fork_id, user_id, len(failed),
                )
                return {"succeeded": 0, "failed": len(failed), "deleted": True}

            if succeeded:
                from app.services.thumbnail_service import ThumbnailService

                try:
                    # Regenerated from the FORKER's rows — the creator's
                    # thumbnail was deliberately not copied.
                    await ThumbnailService().regenerate_for_report(str(fork_id))
                except Exception:
                    logger.warning("Fork hydration: thumbnail failed for %s", fork_id, exc_info=True)

        return {"succeeded": len(succeeded), "failed": len(failed), "deleted": False}

    async def _duplicate_assets(
        self,
        db: AsyncSession,
        original: Report,
        new_report: Report,
        user: User,
    ) -> DuplicatedAssets:
        """Duplicate widgets, queries, visualizations, and artifact with ID remapping.

        Artifact duplication depends on the viz_id_map produced by query/viz
        duplication, so it's handled here as the final step.
        """
        widget_id_map: Dict[str, str] = {}
        query_id_map: Dict[str, str] = {}
        viz_id_map: Dict[str, str] = {}

        # Whether the source report's step rows are credential-differentiated
        # to the source owner and so must not be copied into the fork. Asked
        # of the sources the report runs on (attached, else the
        # organization's, step by step — report_run_data_source_ids):
        #   - user-scoped connections (auth_policy != system_only) — such a
        #     report is forkable (see check_eligibility); the fork gets no
        #     rows and no code, and hydrate_fork fills in what the forker's
        #     own credentials can run.
        #   - RLS relations — the shared snapshot is the OWNER's row slice of a
        #     shared system_only materialization, so copying it hands the
        #     forker rows their own identity would never return. These live on
        #     system_only connections, so the user-scoped check alone misses
        #     them.
        from app.services import viewer_data_policy

        # Resolved once for both questions (as report_service.get_report does).
        run_source_ids = await viewer_data_policy.report_run_data_source_ids(db, str(original.id))
        user_scoped = await viewer_data_policy.has_user_scoped_connections(
            db, str(original.id), run_source_ids=run_source_ids)
        strict_source = user_scoped or await viewer_data_policy._any_rls_relation(db, run_source_ids)

        # `code` needs a NARROWER rule than `data`.
        #
        # The public report already refuses a withheld reader the SQL itself
        # ("the SQL leaks schema/table/filter details even without rows" —
        # report_service._public_step). Copying it into a fork would hand that
        # reader exactly what the share refused them, so the fork has to apply
        # the same rule.
        #
        # But only for user-scoped sources. Under RLS the connection is
        # system_only: the forker CAN run the query, they just resolve a
        # different row slice — so withholding the code there would strand a
        # fork that works today, without closing anything. Only a delegated
        # source can leave the forker with no access at all, which is the case
        # the withholding exists for.
        #
        # So the code is held out of the fork here and kept in memory; the
        # hydration pass writes it back per step, but only onto the steps whose
        # run under the forker's own credentials actually succeeded.
        pending_code: Dict[str, str] = {}

        # -- Widgets --
        # A widget only deleted queries used is left behind with them.
        copied_widget_ids = {str(q.widget_id) for q in load_step_closure(
            list(original.queries), [q for q in original.queries if q.deleted_at is None])}
        dropped_widget_ids = {str(q.widget_id) for q in original.queries} - copied_widget_ids
        for old_widget in original.widgets:
            if str(old_widget.id) in dropped_widget_ids:
                continue
            new_widget = Widget(
                title=old_widget.title,
                slug=f"fork-{uuid.uuid4().hex[:8]}",
                status=old_widget.status,
                x=old_widget.x,
                y=old_widget.y,
                width=old_widget.width,
                height=old_widget.height,
                report_id=str(new_report.id),
            )
            db.add(new_widget)
            await db.flush()
            widget_id_map[str(old_widget.id)] = str(new_widget.id)

        # -- Queries & Visualizations --
        # Rows are copied, and their references rewritten, by the shared copy
        # engine (app/services/dashboard_copy.py). The fork keeps its own
        # scope (every live query of the conversation), its widgets, its owner
        # and the data policy below.

        async def widget_for(old_query) -> str:
            old_widget_id = str(old_query.widget_id)
            new_widget_id = widget_id_map.get(old_widget_id)
            if not new_widget_id:
                # Widget not in map — create one for this query
                new_widget = Widget(
                    title=old_query.title or "",
                    slug=f"fork-{uuid.uuid4().hex[:8]}",
                    status="draft",
                    x=0, y=0, width=5, height=9,
                    report_id=str(new_report.id),
                )
                db.add(new_widget)
                await db.flush()
                new_widget_id = str(new_widget.id)
                widget_id_map[old_widget_id] = new_widget_id
            return new_widget_id

        step_overrides = make_step_overrides(
            user_scoped, strict_source,
            await identity_steps(db, [q.default_step for q in original.queries if q.default_step is not None]))

        # Deleted queries stay behind — nothing shows them — unless a step
        # still loads one (load_step reaches deleted queries' steps); that one
        # is copied still deleted. A deleted chart of a copied query is copied
        # still deleted.
        live_queries = [q for q in original.queries if q.deleted_at is None]
        selected = load_step_closure(list(original.queries), live_queries)
        # Query.parameters: the DEFINITION (names, types, labels, defaults,
        # identity bindings) is the dashboard's own design, not anyone's data,
        # so it is copied; saved code reads its parameters by name and would
        # raise KeyError without them. The values the creator last ran with
        # travel on the copied step through redact_applied_params. A filter's
        # option query (by id or by title) is repointed at the fork's copy so
        # the filter never reads the creator's report; a reference to a query
        # outside this report is dropped, and the filter just offers no preset
        # options.
        maps = await copy_query_rows(
            db, selected,
            placement=Placement(report_id=str(new_report.id), widget_for=widget_for, slug_prefix="fork"),
            organization_id=str(new_report.organization_id),
            user_id=str(user.id),
            step_overrides=step_overrides,
            copy_source_refs=False,
        )
        query_id_map.update(maps.query_map)
        viz_id_map.update(maps.viz_map)
        for old_query in selected:
            old_step = old_query.default_step
            if old_step is not None and user_scoped and (old_step.code or "").strip():
                # Held out of the fork and written back by hydration, already
                # pointing its load_step calls at the fork's own steps.
                pending_code[maps.step_map[str(old_step.id)]] = maps.rewrite_code(old_step.code)

        # -- Artifacts (depend on viz_id_map): every dashboard of the conversation --
        new_artifacts: List[ArtifactVersion] = []
        needs_thumbnail = False
        for source in await self._artifacts_to_copy(db, original):
            new_artifact, needs = await self._duplicate_artifact(
                db, source, new_report, user, maps.ids(), strict_source, user_scoped,
            )
            new_artifacts.append(new_artifact)
            needs_thumbnail = needs_thumbnail or needs

        return DuplicatedAssets(
            widget_id_map, query_id_map, viz_id_map, new_artifacts, pending_code,
            needs_thumbnail,
        )

    async def _artifacts_to_copy(self, db: AsyncSession, original: Report) -> List[ArtifactVersion]:
        """The version to copy of each dashboard in the conversation, oldest
        first (so the newest stays newest in the fork).

        Each live dashboard -- page, slides or doc -- gives its newest
        completed version: a failed or still-generating one is never copied.
        Versions from before versions were tied to their dashboard are each a
        dashboard of their own (same id); there is no lineage to tell which
        belong together, so they count as one per mode, its newest -- not one
        fork dashboard per old version.
        """
        from app.models.artifact import Artifact
        from app.services.dashboard_data import draft_version

        dashboards = (await db.execute(select(Artifact).where(
            Artifact.report_id == str(original.id), Artifact.deleted_at.is_(None),
        ))).scalars().all()
        tied: List[ArtifactVersion] = []
        legacy: Dict[str, ArtifactVersion] = {}
        for dashboard in dashboards:
            version = await draft_version(db, dashboard)
            if version is None:
                continue
            if str(version.id) != str(dashboard.id):
                tied.append(version)
                continue
            newest = legacy.get(dashboard.mode)
            if newest is None or version.created_at > newest.created_at:
                legacy[dashboard.mode] = version
        return sorted(tied + list(legacy.values()), key=lambda v: v.created_at)

    async def _duplicate_artifact(
        self,
        db: AsyncSession,
        latest: ArtifactVersion,
        new_report: Report,
        user: User,
        id_map: Dict[str, str],
        strict_source: bool = False,
        user_scoped: bool = False,
    ) -> Tuple[ArtifactVersion, bool]:
        """Duplicate one dashboard's version with remapped visualization_ids.

        Returns the new artifact and whether the fork must draw its own
        thumbnail because it was withheld the creator's and has no hydration
        pass queued to replace it.

        `strict_source` marks a source whose materialized output belongs to the
        creator's identity. Two fields on the artifact are derived from that
        output rather than from the dashboard's definition, so they are dropped
        rather than copied — see the call sites below.
        """

        # Remap every id the artifact carries — not only the
        # `visualization_ids` list, but the ids baked into its source too.
        #
        # Dashboards reach their data by id: `vizById("<viz uuid>")` in page
        # code (182 calls across a live install, and the only id-keyed helper
        # the artifact runtime has), the equivalent references in doc-mode
        # `markdown`, and query ids passed to useParams(). vizById only
        # searches the data the host loaded for THIS artifact, which for a fork
        # is the fork's own visualizations. Remapping just the list left the
        # code asking for the source report's ids, so every fork of a vizById
        # dashboard rendered empty — silently, since vizById returns null
        # rather than raising. (It never fetched the source's data: the
        # failure was empty, not a leak.)
        #
        # remap_ids rewrites the serialized content in one pass, any letter
        # case. Only copied chart, query and step ids are touched, so file ids
        # and anything else pass through unchanged.
        new_content = remap_ids(latest.content or {}, id_map)

        new_artifact = await new_artifact_row(
            db,
            report_id=str(new_report.id),
            user_id=str(user.id),
            organization_id=str(new_report.organization_id),
            mode=latest.mode,
            title=latest.title,
            content=new_content,
            # Authored against the CREATOR's result set, and it states facts
            # about it in prose — real examples carry "the data source has only
            # 9 records" and "two distinct activity types". That is the
            # creator's row count and cardinality, which the forker's own slice
            # need not match. Named as an open residual by the commit that
            # introduced the withholding policy ("artifact prose/content that
            # bakes in creator-derived values at generation time"); dropped
            # here rather than carried into the fork.
            generation_prompt=None if strict_source else latest.generation_prompt,
        )

        # Resources (collections, files, AI) belong to the parent artifact, not
        # the version, so the new parent starts with none and every
        # `resource("<name>")` the copied code makes would 404. Carry the
        # definitions — schema and permissions are part of the app — but never
        # the records, files or usage counters: those are other users' data.
        # Deleted resources are left behind; their names stay reserved only
        # against the source's own older versions, which the fork doesn't have.
        from app.models.artifact_resource import ArtifactResource
        import copy

        resources = (await db.execute(select(ArtifactResource).where(
            ArtifactResource.artifact_id == latest.artifact_id,
            ArtifactResource.deleted_at.is_(None),
        ))).scalars().all()
        for resource in resources:
            db.add(ArtifactResource(
                artifact_id=str(new_artifact.artifact_id),
                organization_id=str(new_report.organization_id),
                name=resource.name,
                kind=resource.kind,
                definition=copy.deepcopy(resource.definition),
            ))

        # The thumbnail is a rendered screenshot of the dashboard — the
        # creator's actual numbers, baked into a PNG. copy_thumbnail is a raw
        # shutil.copy2 with no policy check of its own, so a strict-source fork
        # must not call it: the hydration pass regenerates the thumbnail from
        # the forker's own run instead (rerun_report_steps already does this
        # whenever a step produced fresh data).
        #
        # Only `user_scoped` forks get that hydration pass, though — it is
        # spawned off `pending_code`, which only user-scoped steps enter. An
        # RLS-only fork (strict_source true, user_scoped false) is therefore
        # withheld the creator's thumbnail with nothing queued to make its own,
        # and kept the creator's card picture on main. Ask for one directly;
        # the fork's steps carry their own rows, so there is something to draw.
        # Recorded, not acted on: this runs before the fork's transaction
        # commits, so a task spawned here could look for a report that is not
        # there yet. The route spawns it after the commit, exactly as it does
        # for `pending_code`.
        needs_thumbnail = bool(latest.thumbnail_path) and strict_source and not user_scoped
        if latest.thumbnail_path and not strict_source:
            try:
                from app.services.thumbnail_service import ThumbnailService
                thumbnail_service = ThumbnailService()
                new_thumbnail_path = thumbnail_service.copy_thumbnail(
                    str(latest.id), str(new_artifact.id)
                )
                if new_thumbnail_path:
                    new_artifact.thumbnail_path = new_thumbnail_path
            except Exception as e:
                logger.warning("Failed to copy thumbnail during fork: %s", e)

        return new_artifact, needs_thumbnail

    async def _create_fork_summary(
        self,
        db: AsyncSession,
        original: Report,
        new_report: Report,
        user: User,
        query_id_map: Dict[str, str],
        viz_id_map: Dict[str, str],
        new_artifacts: List[ArtifactVersion],
    ):
        """Create a summary completion with asset references for the forked report."""
        # Build asset refs list using NEW IDs. What was deleted in the source
        # (and copied still deleted, or not at all) is not offered to the agent.
        asset_refs: List[Dict[str, Any]] = []
        live_queries = [q for q in original.queries if q.deleted_at is None]

        for old_query in live_queries:
            new_qid = query_id_map.get(str(old_query.id))
            if new_qid:
                asset_refs.append({
                    "type": "query",
                    "id": new_qid,
                    "title": old_query.title or "",
                    "description": old_query.description or "",
                })
            for old_viz in old_query.visualizations:
                new_vid = viz_id_map.get(str(old_viz.id))
                if new_vid and old_viz.deleted_at is None:
                    asset_refs.append({
                        "type": "visualization",
                        "id": new_vid,
                        "title": old_viz.title or "",
                    })

        for new_artifact in new_artifacts:
            asset_refs.append({
                "type": "artifact",
                "id": str(new_artifact.id),
                "title": new_artifact.title or "",
                "mode": new_artifact.mode,
            })

        # Build summary text from conversation context
        summary_parts = []
        summary_parts.append(f'This report was forked from "{original.title}".')

        if live_queries:
            summary_parts.append(f"\n{len(live_queries)} queries were inherited:")
            for old_query in live_queries:
                new_qid = query_id_map.get(str(old_query.id), "")
                step_info = ""
                if old_query.default_step:
                    step = old_query.default_step
                    step_info = f" ({step.type})"
                    if step.description:
                        step_info += f" - {step.description[:100]}"
                viz_ids = [viz_id_map[str(v.id)] for v in old_query.visualizations
                           if str(v.id) in viz_id_map and v.deleted_at is None]
                viz_info = f" | viz: {', '.join(viz_ids)}" if viz_ids else ""
                summary_parts.append(
                    f"- {old_query.title or 'Untitled'}{step_info} [query: {new_qid}{viz_info}]"
                )

        if len(new_artifacts) == 1:
            new_artifact = new_artifacts[0]
            summary_parts.append(
                f"\nAn artifact ({new_artifact.mode} mode) was also inherited: "
                f'"{new_artifact.title or "Untitled"}" [artifact: {str(new_artifact.id)}].'
            )
        elif new_artifacts:
            summary_parts.append(f"\n{len(new_artifacts)} artifacts were also inherited:")
            for new_artifact in new_artifacts:
                summary_parts.append(
                    f'- "{new_artifact.title or "Untitled"}" ({new_artifact.mode} mode) '
                    f"[artifact: {str(new_artifact.id)}]"
                )

        summary_text = "\n".join(summary_parts)

        completion = Completion(
            prompt={"content": ""},
            completion={"content": summary_text},
            status="success",
            model="system",
            turn_index=0,
            role="system",
            message_type="ai_completion",
            report_id=str(new_report.id),
            user_id=str(user.id),
            is_fork_summary="true",
            source_report_id=str(original.id),
            fork_asset_refs=asset_refs,
        )
        db.add(completion)


fork_service = ForkService()
