"""NotifyService — deliver a free-form message to org members across channels.

This is the channel-agnostic generalization of ``send_email``. The agent (or a
scheduled run) hands it a subject/body, optional report-scoped attachments, and a
set of recipient **emails**; the service:

1. **Resolves + authorizes recipients** against the org's ``memberships`` — only
   active members or pending invites are accepted, plus addresses on a domain
   the org's admins approved for notifications (``notify_recipient_policy``,
   off by default). Any other address is rejected. The requesting user (self)
   is ALWAYS added, so the sender keeps a copy.
2. **Always delivers in-app** via :class:`InboxService` (the per-user inbox from
   the notification center) for every recipient that has a user account.
3. **Adds one external nudge per recipient**: the recipient's preferred verified
   chat platform (Teams → Slack) if reachable, else email. Never both — in-app is
   the always-on layer, the external nudge is a one-way pointer back into the app.

The recipient check is the security boundary; it lives here so the internal
``notify`` tool and the external MCP path share exactly one implementation.
An approved outside address gets the email only: no in-app row, no chat DM, no
link into the app, and no identity-scoped rows (it has no account to scope by).

Emails go out a few at a time (``EMAIL_CONCURRENCY``), and an attachment that
is the same for every reader is rendered once for the whole fan-out.
Reply-threading (a recipient replying re-attaches to a report) is kept owner-only
by only passing ``system_completion`` through for the self recipient.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import SOURCE_REPORT_TOOL

logger = logging.getLogger(__name__)

# Preferred chat platforms for the external nudge, in order. Email is the
# universal fallback when none of these is reachable for a recipient.
# Google Chat can only DM users whose DM space with the app already exists
# (they messaged it once, or an admin installed the app for them) — the
# adapter's send_dm resolves it via spaces.findDirectMessage and returns
# False otherwise, so the nudge falls through to the next channel/email.
_CHAT_PLATFORMS = ("teams", "slack", "google_chat")

# How many emails of one notify call are in flight at once. Enough to keep 50
# recipients well inside the tool's time budget, low enough not to look like a
# burst to the organization's mail server.
EMAIL_CONCURRENCY = 5

_TAG_RE = re.compile(r"<[^>]+>")


def attachment_ready(recipient: "ResolvedRecipient") -> bool:
    """A recipient with an account (attachments can be rendered as them)."""
    return bool(recipient.user_id)


def _snippet(body: str, body_format: str, limit: int = 280) -> str:
    """A short plain-text preview of the body for the in-app row."""
    text = body or ""
    if body_format == "html":
        text = _TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


@dataclass
class ResolvedRecipient:
    email: str
    user_id: Optional[str] = None  # None for a pending invite with no account yet
    is_self: bool = False
    name: Optional[str] = None
    # Not a member or invite: an address on a domain the org approved.
    external: bool = False


@dataclass
class RecipientDelivery:
    email: str
    name: Optional[str] = None
    is_self: bool = False
    external: bool = False
    delivered: List[str] = field(default_factory=list)  # channels that succeeded
    failed: List[str] = field(default_factory=list)      # channels that failed
    error: Optional[str] = None


class NotifyService:
    """Resolve recipients and fan a message out across in-app + one external channel."""

    async def resolve_recipients(
        self,
        db: AsyncSession,
        organization: Any,
        sender: Any,
        emails: List[str],
    ) -> Tuple[List[ResolvedRecipient], List[str]]:
        """Validate ``emails`` against the org's memberships and always include self.

        Returns ``(resolved, rejected)``. ``rejected`` holds any requested address
        that is neither an active member or pending invite of this org nor on a
        domain the org approved for notifications — the caller surfaces it but
        it is never delivered to. Self is always first.
        """
        from app.models.membership import Membership
        from app.models.user import User
        from app.services.notify_recipient_policy import approved_domains, outside_address_domain

        org_id = str(getattr(organization, "id", "") or "")
        resolved: List[ResolvedRecipient] = []
        seen: set[str] = set()

        self_email = (getattr(sender, "email", None) or "").strip().lower()
        if self_email:
            resolved.append(ResolvedRecipient(
                email=self_email,
                user_id=str(sender.id),
                is_self=True,
                name=getattr(sender, "name", None),
            ))
            seen.add(self_email)

        wanted = [(e or "").strip().lower() for e in (emails or [])]
        wanted = [e for e in wanted if e and e not in seen]
        if not wanted:
            return resolved, []

        # Build an email → (user_id, name) map for the org's memberships. Active
        # members are keyed by their user's email; pending invites by the
        # membership's own email (no account yet).
        rows = (await db.execute(
            select(Membership, User)
            .outerjoin(User, Membership.user_id == User.id)
            .where(Membership.organization_id == org_id)
            .where(Membership.deleted_at.is_(None))
        )).all()
        member_map: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        for m, u in rows:
            if u is not None and u.email:
                member_map[u.email.strip().lower()] = (str(u.id), getattr(u, "name", None))
            if m.email:
                member_map.setdefault(m.email.strip().lower(), (str(u.id) if u else None, None))

        # Read only when someone outside the memberships was asked for.
        domains: Optional[frozenset] = None

        rejected: List[str] = []
        for email in wanted:
            if email in seen:
                continue
            hit = member_map.get(email)
            if hit is None:
                if domains is None:
                    domains = await approved_domains(db, org_id)
                if domains and outside_address_domain(email) in domains:
                    # No account here, even if the address has one elsewhere:
                    # email only, nothing identity-scoped.
                    resolved.append(ResolvedRecipient(email=email, external=True))
                    seen.add(email)
                elif email not in rejected:
                    rejected.append(email)
                continue
            user_id, name = hit
            resolved.append(ResolvedRecipient(email=email, user_id=user_id, is_self=False, name=name))
            seen.add(email)

        return resolved, rejected

    async def notify(
        self,
        db: AsyncSession,
        *,
        sender: Any,
        organization: Any,
        report: Any = None,
        subject: str,
        body: str,
        body_format: str = "text",
        attachment_specs: Optional[List[Any]] = None,
        recipient_emails: Optional[List[str]] = None,
        source: str = SOURCE_REPORT_TOOL,
        system_completion: Any = None,
        agent_execution_id: Optional[str] = None,
        notification_type: str = "notify",
        subject_extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Deliver to all resolved recipients. Returns per-recipient channel results."""
        attachment_specs = attachment_specs or []
        resolved, rejected = await self.resolve_recipients(
            db, organization, sender, recipient_emails or []
        )

        org_id = str(getattr(organization, "id", "") or "")
        report_id = str(report.id) if report is not None and getattr(report, "id", None) else None
        link = f"/sessions/{report_id}" if report_id else None
        source_id = str(getattr(system_completion, "id", None)) if system_completion is not None else None

        # ---- in-app: one row per recipient that has an account ----
        inapp_user_ids = [r.user_id for r in resolved if r.user_id]
        inapp_ok: set[str] = set()
        if inapp_user_ids:
            try:
                from app.services.inbox_service import inbox_service

                await inbox_service.notify_users(
                    db,
                    organization_id=org_id,
                    user_ids=inapp_user_ids,
                    source=source,
                    type=notification_type,
                    title=subject,
                    body=_snippet(body, body_format),
                    link=link,
                    subject={
                        "kind": "report",
                        "report_id": report_id,
                        "attachments": [
                            {"ref_type": a.ref_type, "ref_id": a.ref_id} for a in attachment_specs
                        ],
                        **(subject_extra or {}),
                    },
                    # actor_user_id is intentionally None so the sender (self) also
                    # receives the in-app copy — notify_users excludes the actor.
                    actor_user_id=None,
                    source_id=source_id,
                    group_key=f"notify:{source_id or report_id or ''}:{(subject or '')[:60]}",
                )
                inapp_ok = set(inapp_user_ids)
            except Exception:  # noqa: BLE001
                logger.exception("notify: in-app delivery failed")

        # ---- external nudge: one channel per recipient ----
        from app.services.email_send_service import EmailSendService

        # One mailer for the whole fan-out: shared attachments are rendered
        # once and its sends can overlap (see EmailSendService).
        mailer = EmailSendService(reuse_attachments=True)
        deliveries: List[RecipientDelivery] = []
        to_email: List[Tuple[RecipientDelivery, ResolvedRecipient, Any]] = []
        try:
            # Chat first, one recipient at a time: finding a verified mapping
            # is database work, and a DM is quick.
            for r in resolved:
                d = RecipientDelivery(email=r.email, name=r.name, is_self=r.is_self, external=r.external)
                deliveries.append(d)
                if r.user_id and r.user_id in inapp_ok:
                    d.delivered.append("in_app")
                # Only attachments carry rows; a plain message needs no reader.
                if attachment_specs:
                    reader = await self._reader(db, r, report)
                else:
                    from app.services.artifact_payload import UNSCOPED as reader
                chat = await self._chat_nudge(
                    db, org_id, report, r, body, body_format, attachment_specs, reader, mailer,
                )
                if chat is not None:
                    channel, ok = chat
                    (d.delivered if ok else d.failed).append(channel)
                else:
                    to_email.append((d, r, reader))

            # Everyone else by email, a few at a time.
            gate = asyncio.Semaphore(EMAIL_CONCURRENCY)

            async def _email(d: RecipientDelivery, r: ResolvedRecipient, reader: Any) -> None:
                async with gate:
                    ok, err = await self._send_email(
                        mailer, db, organization, report, r, subject, body, body_format,
                        attachment_specs,
                        # Reply-threading stays owner-only: only the self
                        # recipient carries the system_completion (so the
                        # owner's reply re-attaches to their report).
                        system_completion if r.is_self else None,
                        agent_execution_id, reader=reader, sender=sender,
                    )
                (d.delivered if ok else d.failed).append("email")
                if not ok and err:
                    d.error = err

            await asyncio.gather(*(_email(d, r, reader) for d, r, reader in to_email))
        finally:
            mailer.cleanup()

        await self._audit_outside(
            db, org_id, sender, report_id, subject, attachment_specs, deliveries, agent_execution_id,
        )

        success = any(d.delivered for d in deliveries)
        return {
            "success": success,
            "results": [
                {
                    "email": d.email,
                    "name": d.name,
                    "is_self": d.is_self,
                    "external": d.external,
                    "delivered": d.delivered,
                    "failed": d.failed,
                    "error": d.error,
                }
                for d in deliveries
            ],
            "rejected": rejected,
        }

    @staticmethod
    async def _audit_outside(
        db, org_id, sender, report_id, subject, attachment_specs, deliveries, agent_execution_id=None,
    ) -> None:
        """Record every message addressed to someone outside the org: who it
        was for, who it reached, and what was attached."""
        outside = [d for d in deliveries if d.external]
        if not outside:
            return
        delivered = [d.email for d in outside if d.delivered]
        details: Dict[str, Any] = {
            "subject": (subject or "")[:300],
            "recipients": [d.email for d in outside],
            "delivered": delivered,
            "attachments": [{"ref_type": a.ref_type, "ref_id": a.ref_id} for a in attachment_specs],
        }
        if agent_execution_id:
            details["agent_execution_id"] = str(agent_execution_id)
        try:
            from app.ee.audit.service import audit_service

            await audit_service.log(
                db=db,
                organization_id=org_id,
                action="report.notified_outside_organization",
                user_id=str(sender.id),
                resource_type="report" if report_id else None,
                resource_id=report_id,
                details=details,
                outcome="success" if delivered else "failure",
            )
        except Exception:  # noqa: BLE001
            logger.exception("notify: audit of outside recipients failed")

    # ---- internal: pick + send one external channel for a recipient ----

    async def _chat_nudge(
        self, db, org_id, report, recipient: ResolvedRecipient,
        body, body_format, attachment_specs, reader, mailer,
    ) -> Optional[Tuple[str, bool]]:
        """DM the recipient on their preferred verified chat platform.

        Returns ``(platform, ok)``, or None when no platform reaches them —
        the caller then emails. Chat needs an account and a verified mapping,
        so invites and outside addresses always get None.
        """
        if not recipient.user_id:
            return None
        for ptype in _CHAT_PLATFORMS:
            try:
                ch = await self._try_chat(
                    db, org_id, ptype, report, recipient, body, body_format, attachment_specs,
                    reader=reader, mailer=mailer,
                )
            except Exception:  # noqa: BLE001
                logger.exception("notify: %s nudge failed for %s", ptype, recipient.email)
                ch = None
            if ch is not None:
                return ptype, ch
        return None

    @staticmethod
    async def _reader(db, recipient: ResolvedRecipient, report: Any) -> Any:
        """Who this recipient's attachments are rendered for.

        Identity-scoped content is rendered as the recipient (their own rows)
        or withheld (no account — an invite or an outside address → None); see
        EmailSendService.resolve_attachment. No report → nothing to scope."""
        from app.services.artifact_payload import UNSCOPED

        if report is None or not attachment_ready(recipient):
            return UNSCOPED if report is None else None
        from app.models.user import User

        return await db.get(User, recipient.user_id)

    async def _try_chat(
        self, db, org_id, ptype, report, recipient, body, body_format, attachment_specs,
        reader: Any = None, mailer: Any = None,
    ) -> Optional[bool]:
        """Send a DM on ``ptype`` if the org has it active and the recipient has a
        verified mapping. Returns the send result, or None if not reachable here
        (so the caller falls through to the next channel / email)."""
        from app.services.external_platform_service import ExternalPlatformService
        from app.services.external_user_mapping_service import ExternalUserMappingService
        from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory

        platform = await ExternalPlatformService().get_platform_by_type(db, org_id, ptype)
        if not platform or not getattr(platform, "is_active", False):
            return None
        mapping = await ExternalUserMappingService().get_mapping_by_app_user(
            db, org_id, ptype, recipient.user_id
        )
        if not mapping or not mapping.is_verified or not mapping.external_user_id:
            return None

        adapter = PlatformAdapterFactory.create_adapter(platform)

        # Google Chat can't open a DM the user never started (no app-auth
        # spaces.setup); "no DM space" means not reachable on this channel,
        # not a failed send — fall through to the next channel / email.
        if hasattr(adapter, "has_dm_space") and not await adapter.has_dm_space(
            mapping.external_user_id
        ):
            return None

        text = self._with_link(body, body_format, report, plain=True)
        ok = await adapter.send_dm(mapping.external_user_id, text)

        # Best-effort attachments — never fail the message over an attachment.
        if ok and attachment_specs:
            files = await self._resolve_files(db, report, None, attachment_specs, reader=reader, mailer=mailer)
            for path, filename in files:
                try:
                    await adapter.send_file_in_dm(mapping.external_user_id, path, filename)
                except Exception:  # noqa: BLE001
                    logger.exception("notify: %s attachment send failed", ptype)
        return bool(ok)

    async def _send_email(
        self, mailer, db, organization, report, recipient, subject, body, body_format,
        attachment_specs, system_completion, agent_execution_id=None, reader: Any = None,
        sender: Any = None,
    ) -> Tuple[bool, Optional[str]]:
        """Email one recipient through the fan-out's mailer: ``(ok, error)``."""
        try:
            out = await mailer.send(
                db,
                recipient=recipient.email,
                subject=subject,
                body=body,
                body_format=body_format,
                attachment_specs=attachment_specs,
                report=report,
                organization=organization,
                system_completion=system_completion,
                agent_execution_id=agent_execution_id,
                recipient_user=reader,
                outside_sender=sender if recipient.external else None,
            )
            return bool(out.success), (None if out.success else out.error)
        except Exception as e:  # noqa: BLE001
            logger.exception("notify: email send failed for %s", recipient.email)
            return False, str(e)

    async def _resolve_files(self, db, report, organization, specs, reader: Any = None, mailer: Any = None) -> List[Tuple[str, str]]:
        """Reuse EmailSendService's report-scoped attachment resolution to produce
        on-disk files for a chat upload: ``[(path, filename)]``. The files
        belong to the fan-out's mailer, which deletes them when it is done."""
        files: List[Tuple[str, str]] = []
        for spec in specs:
            try:
                res, att_dict, _ = await mailer.resolve_attachment(
                    spec, db, report, organization, recipient=reader,
                )
            except Exception:  # noqa: BLE001
                logger.exception("notify: attachment resolution failed")
                continue
            if att_dict and res.success:
                path = att_dict.get("file")
                if path:
                    files.append((path, res.filename or os.path.basename(path)))
        return files

    @staticmethod
    def _with_link(body: str, body_format: str, report: Any, plain: bool) -> str:
        rid = getattr(report, "id", None) if report is not None else None
        if not rid:
            return body
        try:
            from app.settings.config import settings
            base = settings.bow_config.base_url
        except Exception:  # noqa: BLE001
            base = ""
        url = f"{base}/sessions/{rid}"
        return f"{body}\n\n{url}"


notify_service = NotifyService()
