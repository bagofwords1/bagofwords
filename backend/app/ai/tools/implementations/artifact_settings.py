"""Artifact Settings Tool - read or change one artifact's publishing, sharing and schedule.

The agent's door to what the owner does by hand in the artifact's Publish and
Share panels: publish the newest version, set who may open the /d link, put
the data on a refresh schedule and be emailed the link after each refresh.
With it a conversation (or a scheduled task) can make an artifact and hand
back a link that works, instead of only a file.

No rule of its own: every change goes through the same service functions as
the REST routes (dashboard_publish.start_publish/run_publish,
dashboard_settings_service.set_sharing/set_settings), behind the same gates:
the org permission `publish_reports` (the routes' decorator) and the
per-artifact capability each route asks for (dashboard_for). So the agent can
never do more than the user could do in the UI: only the owner makes an
artifact public, the organization's public-link switch holds, a monitoring
dashboard is never public, a deck is never scheduled.

Narrowings on top of the UI:
- The artifact must belong to the current conversation, as the scheduled-task
  tools are scoped to the current report.
- The schedule's emails are self-only (`notify_me`), like send_email: the
  agent cannot subscribe anyone else's inbox to a recurring email.
- `share_with` names people by email and only members of the organization;
  it adds to the people already reached, never removes anyone. Its one-off
  email (`notify_shared`) is the share window's Notify
  (dashboard_share_notify.notify_share) and goes to those people only.

Order of a call: check the names, publish (waits for the run, up to
PUBLISH_WAIT_SECONDS), sharing, the schedule and the rest, then the share
email. A step that fails stops the call; the steps before it stay applied
and are reported in `changed`.
"""

import asyncio
import logging
from typing import Any, AsyncIterator, Dict, Optional, Type

from pydantic import BaseModel
from sqlalchemy import select

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.artifact_settings import ArtifactSettingsInput, ArtifactSettingsOutput
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent

logger = logging.getLogger(__name__)

# How long a call waits for a publish it started before answering with
# 'publishing' (the run goes on in the background either way).
PUBLISH_WAIT_SECONDS = 150


class _Refused(Exception):
    """A requested change the services refused, in words for the agent."""


def _words(e: Exception, action: str) -> str:
    """An AppError / HTTPException as a sentence the agent can relay."""
    status = getattr(e, "status_code", None)
    message = getattr(e, "message", None) or getattr(e, "detail", None) or str(e)
    code = getattr(e, "error_code", None)
    if isinstance(message, dict):
        message = message.get("message") or message.get("detail") or str(message)
    readable = message if message and message != code else None
    if status == 403:
        return f"Not allowed to {action} this artifact" + (f": {readable}" if readable else ".")
    if status == 404:
        return "No such artifact in this organization."
    return f"Could not {action} the artifact: {readable or code or 'unknown error'}"


def _uid(user) -> str:
    return str(getattr(user, "id", ""))


def _is_me(sub: Any, uid: str) -> bool:
    return isinstance(sub, dict) and sub.get("type") == "user" and str(sub.get("id")) == uid


class ArtifactSettingsTool(Tool):
    """Publish, share and schedule an artifact of the current conversation."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="artifact_settings",
            description=(
                "ACTION: Read or change the settings of an artifact (dashboard, page, deck "
                "or document) made in this conversation: publish it, set who can open its "
                "link, schedule its data refresh and email the user the link after each "
                "refresh. Returns the artifact's published link (url).\n\n"
                "When to use: the user wants a link to the artifact ('publish it', 'give "
                "me a link', 'share it with the team', 'make it public'), wants it kept "
                "fresh on a schedule ('refresh it every Monday', 'email me the link every "
                "morning'), or asks about its current state ('is it published?', 'what is "
                "the link?' -- pass only artifact_id to read). To send the link in an email "
                "you write yourself, call this first and put the returned url in "
                "send_email's body.\n\n"
                "Rules:\n"
                "- A link only serves a PUBLISHED version: pass publish=true the first time, "
                "and again after editing the artifact to make the edits live.\n"
                "- visibility: 'internal' (org members) unless the user explicitly asks for "
                "a public link; 'public' means anyone with the link, no sign-in. Some roles "
                "may not share org-wide or publicly: when refused, offer share_with instead.\n"
                "- To share with specific people: share_with=[their emails] (organization "
                "members only; it adds them, nobody loses access). Add notify_shared=true "
                "to email them the link now ('share it with dana@... and let her know'). "
                "Use this, not send_email, to send the link to someone else: send_email "
                "only reaches the current user.\n"
                "- cron_schedule + notify_me=true: the data refreshes on the schedule and "
                "the user is emailed the link after each refresh. A refresh re-runs the "
                "queries; it does not rewrite the page. Prefer this over a scheduled task "
                "when the user only wants fresh numbers on the same page.\n"
                "- Provide only the fields to change; omitted fields stay as they are.\n"
                "- Tell the user the link and who can open it."
            ),
            category="action",
            version="1.0.0",
            input_schema=ArtifactSettingsInput.model_json_schema(),
            output_schema=ArtifactSettingsOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=PUBLISH_WAIT_SECONDS + 60,
            idempotent=False,
            required_permissions=["publish_reports"],
            tags=["artifact", "dashboard", "publish", "share", "schedule", "action"],
            examples=[
                {
                    "input": {"artifact_id": "<artifact_id>", "publish": True, "visibility": "internal"},
                    "description": "Publish the dashboard and share its link with the organization.",
                },
                {
                    "input": {
                        "artifact_id": "<artifact_id>",
                        "publish": True,
                        "visibility": "internal",
                        "cron_schedule": "0 8 * * 1",
                        "notify_me": True,
                    },
                    "description": "Publish, then refresh every Monday 08:00 and email me the link each time.",
                },
                {
                    "input": {
                        "artifact_id": "<artifact_id>",
                        "publish": True,
                        "share_with": ["dana@example.com"],
                        "notify_shared": True,
                        "message": "Here are this week's numbers.",
                    },
                    "description": "Publish, share with one colleague only and email her the link now.",
                },
                {
                    "input": {"artifact_id": "<artifact_id>"},
                    "description": "Read the current settings and link.",
                },
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ArtifactSettingsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ArtifactSettingsOutput

    # ── helpers ──────────────────────────────────────────────────────────

    @staticmethod
    async def _resolve(db, artifact_id: str, report, organization):
        """The artifact (the identity row) for an artifact or version id, if it
        belongs to the current conversation: made in it, or edited in it."""
        from app.models.artifact import Artifact, ArtifactVersion

        artifact = await db.get(Artifact, str(artifact_id))
        if artifact is None:
            version = await db.get(ArtifactVersion, str(artifact_id))
            if version is not None:
                artifact = await db.get(Artifact, str(version.artifact_id))
        if (artifact is None or artifact.deleted_at is not None
                or str(artifact.organization_id) != str(organization.id)):
            return None
        if str(artifact.report_id or "") == str(report.id):
            return artifact
        edited_here = (await db.execute(
            select(ArtifactVersion.id).where(
                ArtifactVersion.artifact_id == str(artifact.id),
                ArtifactVersion.report_id == str(report.id),
                ArtifactVersion.deleted_at.is_(None),
            ).limit(1)
        )).scalar_one_or_none()
        return artifact if edited_here else None

    @staticmethod
    async def _version_made_here(db, artifact, report) -> Optional[str]:
        """This conversation's newest completed version: what 'publish' means
        here, even if another conversation edits the same dashboard."""
        from app.models.artifact import ArtifactVersion

        return (await db.execute(
            select(ArtifactVersion.id).where(
                ArtifactVersion.artifact_id == str(artifact.id),
                ArtifactVersion.report_id == str(report.id),
                ArtifactVersion.deleted_at.is_(None),
                ArtifactVersion.status == "completed",
            ).order_by(ArtifactVersion.version.desc()).limit(1)
        )).scalar_one_or_none()

    async def _publish(self, db, artifact, report, user, organization) -> dict:
        """Start a publish and wait for it (bounded). Returns publish_status."""
        from app.core import fire_and_forget
        from app.services import dashboard_access, dashboard_publish, dashboard_settings_service

        try:
            artifact = await dashboard_settings_service.dashboard_for(
                db, str(artifact.id), user, organization, dashboard_access.CAP_PUBLISH)
            version_id = await self._version_made_here(db, artifact, report)
            release = await dashboard_publish.start_publish(db, artifact, user, organization,
                                                            version_id=version_id)
        except Exception as e:
            raise _Refused(_words(e, "publish")) from e
        release_id = str(release.id)
        task = fire_and_forget.spawn(dashboard_publish.run_publish(release_id))
        if isinstance(task, asyncio.Future):
            # asyncio.wait never cancels: a timed-out wait leaves the publish running.
            await asyncio.wait({task}, timeout=PUBLISH_WAIT_SECONDS)
        await self._reload(db, artifact, release)
        return await dashboard_publish.publish_status(db, artifact)

    @staticmethod
    async def _reload(db, *objs) -> None:
        """The publish ran in sessions of its own: this session's copies of the
        artifact and its release still hold what they were before it (the
        identity map answers later queries with them). Read them again."""
        for obj in objs:
            try:
                await db.refresh(obj)
            except Exception:  # a row the run deleted (a failed attempt's): nothing to read
                pass

    async def _state(self, db, artifact, uid: str) -> dict:
        from app.services import dashboard_publish
        from app.settings.config import settings as app_settings

        await db.refresh(artifact)
        status = await dashboard_publish.publish_status(db, artifact)
        shared_with: list[str] = []
        if (artifact.visibility or "none") == "shared":
            shared_with = await self._emails(db, await self._viewer_ids(db, artifact))
        live = status.get("published")
        latest = status.get("latest") or {}
        ref = artifact.slug or str(artifact.id)
        base = (app_settings.bow_config.base_url or "").rstrip("/")
        return {
            "artifact_id": str(artifact.id),
            "title": artifact.title,
            "mode": artifact.mode,
            "published": live is not None,
            "publish_status": latest.get("status"),
            "publish_error": latest.get("error") if latest.get("status") == "failed" else None,
            "published_version": live.get("source_version_number") if live else None,
            "has_unpublished_changes": bool(status.get("has_unpublished_changes")) and live is not None,
            "visibility": artifact.visibility or "none",
            "url": f"{base}/d/{ref}" if live is not None else None,
            "shared_with": shared_with,
            "cron_schedule": artifact.cron_schedule,
            "notify_me": any(_is_me(s, uid) for s in (artifact.notification_subscribers or [])),
            "refresh_on_view": bool(artifact.refresh_on_view),
            "description": artifact.description,
            "slug": artifact.slug,
        }

    @staticmethod
    async def _viewer_ids(db, artifact) -> list[str]:
        """The people the artifact is shared with by name (view grants)."""
        from app.services import dashboard_settings_service

        return list((await dashboard_settings_service.get_sharing(db, artifact))["user_ids"] or [])

    @staticmethod
    async def _emails(db, user_ids: list[str]) -> list[str]:
        from app.models.user import User

        if not user_ids:
            return []
        rows = (await db.execute(select(User.id, User.email).where(User.id.in_(user_ids)))).all()
        by_id = {str(i): e for i, e in rows if e}
        return [by_id[str(u)] for u in user_ids if str(u) in by_id]

    async def _notify(self, db, artifact, user, organization, emails: list[str], message) -> tuple[list, list, list]:
        """The share email, now. Returns (sent, failed, notes)."""
        from app.schemas.notification_schema import NotificationChannel
        from app.services import dashboard_access, dashboard_settings_service
        from app.services.dashboard_share_notify import notify_share

        try:
            target = await dashboard_settings_service.dashboard_for(
                db, str(artifact.id), user, organization, dashboard_access.CAP_SHARE)
            response = await notify_share(db, target, actor=user, organization=organization,
                                          recipients=emails, channels=[NotificationChannel.EMAIL],
                                          message=message)
        except Exception as e:
            code = getattr(e, "error_code", None)
            if code == "dashboard.share_requires_publish":
                raise _Refused("Nobody was emailed: the link needs a finished published version first "
                               "(publish=true, and wait for it to finish).") from e
            if "SMTP" in str(getattr(e, "message", "") or e):
                raise _Refused("Nobody was emailed: email is not set up for this organization. "
                               "The link works; send it to them another way.") from e
            raise _Refused("Nobody was emailed. " + _words(e, "notify people about")) from e
        sent = [r for c in response.dispatched for r in c.recipients]
        failed = [r for c in response.errors for r in c.recipients]
        skipped = [r for c in response.skipped for r in c.recipients]
        notes = []
        if failed:
            reason = next((c.error for c in response.errors if c.error), None)
            notes.append("The email could not be sent to " + ", ".join(failed)
                         + (f" ({reason})" if reason else "") + ".")
        if skipped:
            notes.append("Not emailed (they cannot open this artifact's rows): " + ", ".join(skipped) + ".")
        return sent, failed + skipped, notes

    @staticmethod
    def _end(output: ArtifactSettingsOutput, summary: str) -> ToolEndEvent:
        return ToolEndEvent(
            type="tool.end",
            payload={
                "output": output.model_dump(),
                "observation": {"summary": summary, "success": output.success, "artifacts": []},
            },
        )

    # ── run ──────────────────────────────────────────────────────────────

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            data = ArtifactSettingsInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={"artifact_id": data.artifact_id, "publish": bool(data.publish)})

        db = runtime_ctx.get("db")
        user = runtime_ctx.get("user")
        report = runtime_ctx.get("report")
        organization = runtime_ctx.get("organization")
        if not db or not user or not report or not organization:
            msg = "Artifact settings need an active conversation and a signed-in user."
            yield self._end(ArtifactSettingsOutput(success=False, error=msg), msg)
            return

        uid = _uid(user)  # read once: a service's own rollback expires the ORM objects
        artifact = await self._resolve(db, data.artifact_id, report, organization)
        if artifact is None:
            msg = "No artifact with that id was found in this conversation."
            yield self._end(ArtifactSettingsOutput(success=False, error=msg), msg)
            return

        share_emails = list(dict.fromkeys(e.strip().lower() for e in (data.share_with or []) if e and e.strip()))
        if data.notify_shared and not share_emails:
            msg = ("notify_shared needs share_with: name the people (emails) to tell. "
                   "To email yourself, use send_email.")
            yield self._end(ArtifactSettingsOutput(success=False, error=msg, **await self._state(db, artifact, uid)), msg)
            return
        if share_emails and data.visibility == "none":
            msg = "share_with and visibility='none' contradict each other: nothing changed."
            yield self._end(ArtifactSettingsOutput(success=False, error=msg, **await self._state(db, artifact, uid)), msg)
            return

        wants_settings = any(v is not None for v in (
            data.cron_schedule, data.notify_me, data.refresh_on_view, data.description, data.slug))
        wants_change = (bool(data.publish) or data.visibility is not None or wants_settings
                        or bool(share_emails))

        changed: list[str] = []
        notes: list[str] = []
        error: Optional[str] = None

        if wants_change:
            from app.core.permission_resolver import resolve_permissions

            resolved = await resolve_permissions(db, uid, str(organization.id))
            if not resolved.has_org_permission("publish_reports"):
                msg = "Not allowed: publishing and sharing artifacts needs the 'publish_reports' permission."
                state = await self._state(db, artifact, uid)
                yield self._end(ArtifactSettingsOutput(success=False, error=msg, **state), msg)
                return

            # Org-wide before anything changes, so a refused share does not
            # publish half the request (set_sharing checks it again).
            from app.services.org_sharing_policy import may_share_to_organization, widens_to_org
            if (widens_to_org(artifact.visibility, data.visibility)
                    and not await may_share_to_organization(db, user, organization.id)):
                msg = ("Not allowed: sharing with the whole organization or by public link is turned off "
                       "for this user's role. Nothing was done. Share with named people instead "
                       "(share_with), or leave visibility unset.")
                yield self._end(ArtifactSettingsOutput(success=False, error=msg, **await self._state(db, artifact, uid)), msg)
                return

        # Names first: an address outside the organization refuses the whole
        # call before anything changes (a typo must not publish half a request).
        share_ids: dict[str, str] = {}
        if share_emails:
            from app.services.dashboard_share_notify import org_member_ids_by_email

            share_ids = await org_member_ids_by_email(db, str(organization.id), share_emails)
            outside = [e for e in share_emails if e not in share_ids]
            if outside:
                msg = ("Not members of this organization: " + ", ".join(outside)
                       + ". Artifacts are shared only with members. Nothing was done: the artifact "
                       + ("was not published, " if data.publish else "")
                       + "was not shared and nobody was emailed.")
                yield self._end(ArtifactSettingsOutput(success=False, error=msg, **await self._state(db, artifact, uid)), msg)
                return

        sent: list[str] = []
        failed: list[str] = []
        try:
            from app.services import dashboard_access, dashboard_settings_service

            # 1. Publish.
            publishing = False
            if data.publish:
                status = await self._publish(db, artifact, report, user, organization)
                latest = status.get("latest") or {}
                if latest.get("status") == "failed":
                    failures = "; ".join(f"{f.get('step')}: {f.get('reason')}"
                                         for f in (latest.get("step_failures") or [])[:3])
                    raise _Refused("Publishing failed: " + (latest.get("error") or failures or "unknown error")
                                   + ". The previously published version (if any) stays live.")
                if latest.get("status") == "publishing":
                    publishing = True
                    changed.append("publish started")
                    notes.append("Publishing is still running; the link serves the new version once it finishes.")
                else:
                    changed.append(f"published version {(status.get('published') or {}).get('source_version_number')}")

            # 2. Sharing.
            current = artifact.visibility or "none"
            visibility = data.visibility
            if share_emails and visibility is None:
                # Named people on a link nobody else opens: 'shared'. On an
                # internal or public link they can open it already.
                visibility = "shared" if current in ("none", "shared") else current
            viewer_ids = None
            added: list[str] = []
            if share_emails and visibility == "shared":
                existing = await self._viewer_ids(db, artifact) if current == "shared" else []
                added = [e for e in share_emails if share_ids[e] not in existing]
                viewer_ids = list(dict.fromkeys([*existing, *(share_ids[e] for e in share_emails)]))
            elif share_emails:
                notes.append(f"The link is {visibility}: " + ", ".join(share_emails) + " can already open it.")
            if visibility is not None and (visibility != current or (viewer_ids is not None and added)):
                try:
                    shared = await dashboard_settings_service.dashboard_for(
                        db, str(artifact.id), user, organization, dashboard_access.CAP_SHARE)
                    saved = await dashboard_settings_service.set_sharing(
                        db, shared, visibility=visibility, user_ids=viewer_ids, group_ids=None,
                        current_user=user, organization=organization, before_publish=publishing)
                except Exception as e:
                    if getattr(e, "error_code", None) == "dashboard.share_requires_publish":
                        raise _Refused("Sharing needs a published version: call again with publish=true.") from e
                    raise _Refused(_words(e, "share")) from e
                if visibility != current:
                    changed.append(f"visibility -> {visibility}")
                usage = saved.get("usage_history")
                if usage and visibility != "none":
                    agents = ", ".join(usage["agents"]) or "the agents"
                    notes.append({
                        "all": f"Viewers will see usage of {agents}.",
                        "some": f"Viewers will see usage of {agents}, without the charts that hold prompts or answers.",
                        "none": f"Only managers of {agents} can open this version.",
                    }[usage["viewers_see"]])
                if added:
                    changed.append("shared with " + ", ".join(added))

            # 3. Schedule and the rest.
            if wants_settings:
                changes: dict = {}
                if data.cron_schedule is not None:
                    changes["cron_schedule"] = data.cron_schedule
                if data.refresh_on_view is not None:
                    changes["refresh_on_view"] = data.refresh_on_view
                if data.description is not None:
                    changes["description"] = data.description
                if data.slug is not None:
                    changes["slug"] = data.slug
                if data.notify_me is not None:
                    others = [s for s in (artifact.notification_subscribers or []) if not _is_me(s, uid)]
                    changes["notification_subscribers"] = (
                        others + [{"type": "user", "id": uid}] if data.notify_me else others)
                try:
                    target = await dashboard_settings_service.dashboard_for(
                        db, str(artifact.id), user, organization, dashboard_access.CAP_SETTINGS)
                    await dashboard_settings_service.set_settings(
                        db, target, changes, current_user=user, organization=organization)
                except Exception as e:
                    raise _Refused(_words(e, "change the settings of")) from e
                for key in ("cron_schedule", "notification_subscribers", "refresh_on_view", "description", "slug"):
                    if key in changes:
                        label = "notify_me" if key == "notification_subscribers" else key
                        changed.append(label)
                schedule_now = artifact.cron_schedule if data.cron_schedule is None else (data.cron_schedule.strip() or None)
                if data.notify_me and not schedule_now:
                    notes.append("No schedule is set: emails are sent after scheduled refreshes only. "
                                 "Set cron_schedule to start them.")

            # 4. Tell them, once.
            if data.notify_shared:
                sent, failed, told = await self._notify(db, artifact, user, organization, share_emails, data.message)
                notes.extend(told)
                if sent:
                    changed.append("emailed the link to " + ", ".join(sent))
                elif failed:
                    raise _Refused("Nobody was emailed.")
        except _Refused as e:
            # The services check everything before they change anything (and
            # roll back themselves where a write fails), so a refusal leaves
            # nothing half-applied. No rollback here: it would expire every
            # object the agent's shared session holds.
            error = str(e)
        except Exception as e:  # an unexpected failure: still report what was applied
            logger.exception("artifact_settings failed: %s", e)
            # A failed flush leaves the session unusable until rolled back.
            await db.rollback()
            error = f"Could not change the artifact: {e}"

        state = await self._state(db, artifact, uid)
        if state["published"] and state["has_unpublished_changes"] and not data.publish:
            notes.append("The live link shows an older version; publish again to make the latest edits live.")
        if not state["published"] and not data.publish:
            notes.append("Not published yet: there is no link until it is published (publish=true).")

        output = ArtifactSettingsOutput(success=error is None, changed=changed, notes=notes, error=error,
                                        notified=sent, notify_failed=failed, **state)
        parts = []
        if changed:
            parts.append("Changed: " + ", ".join(changed) + ".")
        if error:
            parts.append(error)
        if state["url"]:
            parts.append(f"Link ({state['visibility']}): {state['url']}")
        if state["shared_with"]:
            parts.append("Shared with: " + ", ".join(state["shared_with"]) + ".")
        if state["cron_schedule"]:
            parts.append(f"Refresh schedule: {state['cron_schedule']}" + (" (emails you the link)" if state["notify_me"] else ""))
        parts.extend(notes)
        yield self._end(output, " ".join(parts) or "Artifact settings read.")
