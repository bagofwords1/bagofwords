"""Shared service for sending free-form emails with report-scoped attachments.

Both the internal agent tool (``app.ai.tools.implementations.send_email``) and
the external MCP tool (``app.ai.tools.mcp.send_email``) delegate here so the
security-sensitive attachment-scoping logic lives in exactly one place.

Attachments are generated on the fly from objects the assistant already
produced — a visualization/query result (CSV/XLSX), an artifact (PPTX for
slides, PDF for pages), or an uploaded file (as-is). Every reference is checked
against the supplied report / organization, so a caller can only attach objects
belonging to that scope; it can never exfiltrate arbitrary objects.
"""

from typing import Any, Dict, List, Optional, Tuple
from io import BytesIO
import asyncio
import html
import os
import re
import tempfile
import logging
from sqlalchemy.exc import IntegrityError

from app.ai.tools.schemas.send_email import (
    EmailAttachmentSpec,
    SendEmailAttachmentResult,
    SendEmailOutput,
)

# `_UNSET` ("no reader given") renders the stored snapshot, as every caller got
# before per-recipient rendering. Distinct from None: a reader with no account.
from app.services.artifact_payload import UNSCOPED as _UNSET

logger = logging.getLogger(__name__)


# Strong right-to-left Unicode blocks: Hebrew, Arabic, Arabic Supplement,
# Syriac, Thaana, NKo, Samaritan, Mandaic, plus the Hebrew/Arabic presentation
# forms. A character in any of these ranges is "strong RTL" per the Unicode
# bidi algorithm.
_RTL_CHARS = re.compile(
    "[֐-׿؀-ۿ܀-ݏݐ-ݿހ-޿"
    "߀-߿ࠀ-࠿ࡀ-࡟ࢠ-ࣿ"
    "יִ-ﭏﭐ-﷿ﹰ-﻿]"
)
# Strong left-to-right letters: Latin (incl. accented), plus Greek and Cyrillic
# so a body in one of those isn't misread as neutral. Digits, whitespace, and
# punctuation are bidi-neutral and deliberately excluded from the count.
_LTR_CHARS = re.compile(
    "[A-Za-zÀ-ɏͰ-ϿЀ-ӿ]"
)
# For HTML bodies we score the visible text only — tags, attribute values, and
# entities are English-looking markup and would otherwise dilute the RTL ratio.
_HTML_TAG = re.compile(r"<[^>]+>")
_HTML_ENTITY = re.compile(r"&[#0-9A-Za-z]+;")

# Any strong-RTL letters at or above this share of strong letters flips the body
# to RTL. Kept low because pure/mostly-English bodies have *zero* RTL letters, so
# the margin is wide; a Hebrew report peppered with English identifiers still
# clears it comfortably.
_RTL_THRESHOLD = 0.30

# RIGHT-TO-LEFT MARK — an invisible strong-RTL character. Prefixed to a
# plain-text body so clients that honour it anchor the base direction; harmless
# in clients that ignore it.
_RLM = "‏"


def detect_text_direction(
    text: str, *, is_html: bool = False, threshold: float = _RTL_THRESHOLD
) -> str:
    """Return ``"rtl"`` or ``"ltr"`` for ``text`` by scoring strong letters.

    The body of a free-form email is written by the agent and carries no
    direction hint, so we infer one: count strong-RTL vs strong-LTR letters and
    call it RTL when RTL letters are at least ``threshold`` of the total. Bodies
    with no RTL letters are always LTR. For ``is_html`` bodies the markup is
    stripped first so tag/attribute text can't tip the balance.
    """
    if not text:
        return "ltr"
    if is_html:
        text = _HTML_ENTITY.sub(" ", _HTML_TAG.sub(" ", text))
    rtl = len(_RTL_CHARS.findall(text))
    if rtl == 0:
        return "ltr"
    ltr = len(_LTR_CHARS.findall(text))
    total = rtl + ltr
    if total == 0:
        return "ltr"
    return "rtl" if (rtl / total) >= threshold else "ltr"


# Default export format per ref_type when the caller doesn't specify one.
_DEFAULT_FORMAT = {
    "visualization": "csv",
    "query": "csv",
    "artifact": None,  # resolved from artifact.mode (slides -> pptx, page -> pdf)
    "file": None,      # original format
}

# MIME (maintype, subtype) per export format, in the fastapi-mail dict shape.
_MIME = {
    "csv": ("text", "csv"),
    "xlsx": ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "pptx": ("application", "vnd.openxmlformats-officedocument.presentationml.presentation"),
    "pdf": ("application", "pdf"),
}


PERSONAL_DATA_WITHHELD = (
    "Not attached: it contains data scoped to each viewer that this recipient "
    "cannot receive — open it in the app instead"
)


async def _artifact_identity_scoped(db, artifact) -> bool:
    """Whether any visualization this artifact renders is identity-scoped."""
    from app.services.artifact_payload import _viz_steps
    from app.services.report_bursting import identity_scoped_step_ids

    included = set((artifact.content or {}).get("visualization_ids") or [])
    step_ids = [
        str(step.id) for viz, _q, step in await _viz_steps(db, artifact)
        if step is not None and (not included or str(viz.id) in included)
    ]
    return bool(await identity_scoped_step_ids(db, step_ids))


def _slugify(name: str) -> str:
    name = (name or "attachment").strip()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
    return name or "attachment"


def _content_disposition(filename: str) -> str:
    """Build a Content-Disposition value that displays ``filename`` reliably.

    Plain ``filename="..."`` for ASCII names; RFC 2231 ``filename*`` for names
    with non-ASCII characters so mail clients render them correctly.
    """
    try:
        filename.encode("ascii")
        safe = filename.replace('"', "")
        return f'attachment; filename="{safe}"'
    except UnicodeEncodeError:
        from urllib.parse import quote
        return f"attachment; filename*=UTF-8''{quote(filename)}"


def _att_dict(path: str, filename: str, maintype: str, subtype: str) -> Dict[str, Any]:
    """Build a fastapi-mail attachment dict that sets BOTH the MIME type and the
    displayed filename.

    This fastapi-mail version reads ``mime_type``/``mime_subtype`` for the part
    type and otherwise derives the filename from the on-disk basename — so the
    displayed name is controlled via an explicit Content-Disposition header.
    """
    return {
        "file": path,
        "mime_type": maintype,
        "mime_subtype": subtype,
        "headers": {"Content-Disposition": _content_disposition(filename)},
    }


def _write_temp(content: bytes, suffix: str) -> str:
    fd, path = tempfile.mkstemp(suffix=suffix, prefix="bow_email_attach_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
    except Exception:
        try:
            os.unlink(path)
        except Exception:
            pass
        raise
    return path


class EmailSendService:
    """Resolve report-scoped attachments and send a free-form email.

    One instance per message by default. A fan-out to many recipients
    (``NotifyService``) shares one instance built with ``reuse_attachments``:
    an attachment that is the same for every reader is then rendered once, the
    files are kept until :meth:`cleanup`, and :meth:`send` may be awaited for
    several recipients at once on the same session — its database work is
    serialized by a lock and the transport call does none.
    """

    # Per-attempt ceiling for the transport, so one hung server cannot hold a
    # whole fan-out.
    SEND_TIMEOUT_S = 30.0

    def __init__(self, *, reuse_attachments: bool = False) -> None:
        self._reuse = reuse_attachments
        self._db_lock = asyncio.Lock()
        self._attachments: Dict[Tuple[Any, ...], Tuple[Any, Any]] = {}
        self._kept_temp_paths: List[str] = []
        self._preflights: Dict[bool, Any] = {}
        self._integration: Dict[str, Any] = {}

    def cleanup(self) -> None:
        """Delete the attachment files a ``reuse_attachments`` instance kept."""
        for p in self._kept_temp_paths:
            try:
                os.unlink(p)
            except Exception:
                pass
        self._kept_temp_paths = []
        self._attachments = {}

    @staticmethod
    async def _claim_agent_delivery(db, agent_execution_id: str, recipient: str) -> bool:
        """Persist a unique claim before the irreversible provider call.

        A provider timeout can mean the message was accepted, so a claim is
        intentionally retained even if the send later reports an error.
        """
        from app.models.email_delivery_claim import EmailDeliveryClaim

        try:
            async with db.begin_nested():
                db.add(EmailDeliveryClaim(
                    agent_execution_id=agent_execution_id,
                    recipient=recipient.strip().lower(),
                ))
                await db.flush()
        except IntegrityError:
            return False
        await db.commit()
        return True

    async def send(
        self,
        db,
        *,
        recipient: str,
        subject: str,
        body: str,
        body_format: str = "text",
        attachment_specs: Optional[List[EmailAttachmentSpec]] = None,
        report: Any = None,
        organization: Any = None,
        system_completion: Any = None,
        user: Any = None,
        agent_execution_id: Optional[str] = None,
        recipient_user: Any = _UNSET,
        outside_sender: Any = None,
    ) -> SendEmailOutput:
        """Send an email to ``recipient`` with the given attachments.

        Attachments are resolved against ``report`` / ``organization`` for
        scoping. Attachment failures are reported per-item but never block the
        send. Returns a :class:`SendEmailOutput`.

        When the org has an Email integration, the message goes out the analyst
        mailbox, gets a report deep link appended, and is threaded so the
        recipient's reply re-attaches to this report (``system_completion`` is
        stamped with the thread root).

        ``recipient_user`` is who the attachments are rendered for (see
        resolve_attachment); omitted, they export the stored snapshot.

        ``outside_sender`` marks a recipient who is not in the organization
        (an approved outside address): the user the message is sent for. Such
        a reader cannot open the report, so the footer names who sent it
        instead of linking to it.
        """
        attachment_specs = attachment_specs or []

        temp_paths: List[str] = []
        attachment_dicts: List[Dict[str, Any]] = []
        attachment_results: List[SendEmailAttachmentResult] = []
        try:
            from app.services.notification_service import notification_service

            subtype = "html" if body_format == "html" else "plain"
            org_id = getattr(organization, "id", None)

            # Everything that touches the database happens under the lock, so
            # a shared instance can send to several recipients at once.
            async with self._db_lock:
                for spec in attachment_specs:
                    result, att_dict, temp_path = await self.resolve_attachment(
                        spec, db, report, organization, user=user, recipient=recipient_user,
                    )
                    attachment_results.append(result)
                    if att_dict:
                        attachment_dicts.append(att_dict)
                    if temp_path:
                        temp_paths.append(temp_path)

                # Does the org have an Email integration (analyst mailbox)? Drives
                # the From identity, the reply-to copy, and report re-attachment.
                integration = await self._integration_info(db, org_id)
                preflight = await self._outbound_preflight(db, org_id, bool(attachment_dicts))

            # Thread context: reuse this report's existing email root if it has
            # one (the agent is answering an email thread); otherwise start a new
            # thread rooted at this message's id and stamp it on the completion.
            existing_root = getattr(system_completion, "external_thread_ts", None) if system_completion else None
            new_root = None
            message_id = None
            in_reply_to = None
            references = None
            if integration:
                from app.services.email.message_builder import make_message_id

                if existing_root and getattr(system_completion, "external_platform", None) == "email":
                    message_id = make_message_id()
                    in_reply_to = existing_root
                    references = [existing_root]
                else:
                    new_root = make_message_id()
                    message_id = new_root

            # Auto-detect the body's language direction and wrap RTL content so
            # Hebrew/Arabic emails don't render left-to-right. Done before the
            # report link is appended so the (LTR) URL stays outside the wrapper.
            body = self._apply_direction(body, subtype)

            if outside_sender is not None:
                body = self._append_sender_line(body, subtype, outside_sender)
            else:
                body = self._append_report_link(
                    body, subtype, report, can_reply=bool(integration and integration.get("inbound"))
                )

            claimed = True
            if agent_execution_id:
                async with self._db_lock:
                    claimed = await self._claim_agent_delivery(db, agent_execution_id, recipient)
            if not claimed:
                return SendEmailOutput(
                    success=False,
                    recipient=recipient,
                    subject=subject,
                    attachments=attachment_results,
                    error="An email was already attempted for this recipient in this agent run.",
                )

            send_result = await notification_service.send_custom_email(
                recipients=[recipient],
                subject=subject,
                body=body,
                subtype=subtype,
                attachments=attachment_dicts or None,
                db=db,
                organization_id=org_id,
                purpose="analyst",
                message_id=message_id,
                in_reply_to=in_reply_to,
                references=references,
                timeout=self.SEND_TIMEOUT_S,
                preflight=preflight,
            )

            success = send_result.status == "sent"

            # On a fresh thread, record the root on the completion so the
            # recipient's reply re-attaches to THIS report.
            if success and new_root and system_completion is not None:
                try:
                    system_completion.external_platform = "email"
                    system_completion.external_user_id = recipient
                    system_completion.external_thread_ts = new_root
                    system_completion.external_message_ts = new_root
                    system_completion.external_channel_id = recipient
                    system_completion.external_channel_type = "im"
                except Exception as e:  # noqa: BLE001
                    logger.warning("Failed to stamp email thread root on completion: %s", e)
            return SendEmailOutput(
                success=success,
                recipient=recipient,
                subject=subject,
                attachments=attachment_results,
                error=None if success else (send_result.error or "Failed to send email"),
            )
        finally:
            # Only remove temp files we created; never touch persistent paths
            # (uploaded files, generated artifact PDFs in uploads/).
            for p in temp_paths:
                try:
                    os.unlink(p)
                except Exception:
                    pass

    async def _integration_info(self, db, org_id) -> Optional[Dict[str, Any]]:
        """`_email_integration_info`, read once per instance and organization."""
        key = str(org_id or "")
        if key not in self._integration:
            self._integration[key] = await self._email_integration_info(db, org_id)
        return self._integration[key]

    async def _outbound_preflight(self, db, org_id, has_attachments: bool) -> Any:
        """The transport for this organization, resolved once per instance."""
        if has_attachments not in self._preflights:
            from app.services.notification_service import notification_service

            self._preflights[has_attachments] = await notification_service.preflight_outbound(
                db, org_id, purpose="analyst", check_attachments=has_attachments,
            )
        return self._preflights[has_attachments]

    async def _email_integration_info(self, db, org_id) -> Optional[Dict[str, Any]]:
        """Return {"inbound": bool} if the org has an active Email integration, else None."""
        if db is None or not org_id:
            return None
        try:
            from sqlalchemy import select
            from app.models.external_platform import ExternalPlatform

            stmt = select(ExternalPlatform).where(
                ExternalPlatform.organization_id == org_id,
                ExternalPlatform.platform_type == "email",
                ExternalPlatform.is_active == True,  # noqa: E712
            )
            res = await db.execute(stmt)
            platform = res.scalar_one_or_none()
            if not platform:
                return None
            cfg = platform.platform_config or {}
            return {"inbound": bool(cfg.get("inbound_enabled"))}
        except Exception:  # noqa: BLE001
            return None

    def _apply_direction(self, body: str, subtype: str) -> str:
        """Wrap an RTL body so email clients render it right-to-left.

        Detects direction from the body itself (see ``detect_text_direction``).
        For HTML, an RTL body is wrapped in a ``dir="rtl"`` container — this sets
        the base paragraph direction *and* flips table column / list-marker order
        that clients otherwise lay out LTR. Runs of embedded English inside still
        get their correct per-run direction from the client's bidi algorithm.
        For plain text there is no markup to set, so we prefix a RIGHT-TO-LEFT
        MARK. LTR bodies are returned unchanged. Called before the report-link
        footer is appended, so the (LTR) deep-link URL stays outside the wrapper.
        """
        if not body:
            return body
        if detect_text_direction(body, is_html=(subtype == "html")) != "rtl":
            return body
        if subtype == "html":
            return f'<div dir="rtl" style="text-align:right">{body}</div>'
        return f"{_RLM}{body}"

    def _append_report_link(self, body: str, subtype: str, report: Any, can_reply: bool) -> str:
        """Append a report deep link (and reply hint) to the email body."""
        rid = getattr(report, "id", None)
        if not rid:
            return body
        try:
            from app.settings.config import settings
            base = settings.bow_config.base_url
        except Exception:  # noqa: BLE001
            base = ""
        url = f"{base}/sessions/{rid}"
        hint = (
            "Reply to this email to continue the conversation, or open it in BOW:"
            if can_reply else "Open this in BOW:"
        )
        if subtype == "html":
            return (
                f"{body}<hr>"
                f"<p style=\"color:#888;font-size:12px\">{hint}<br>"
                f"<a href=\"{url}\">{url}</a></p>"
            )
        return f"{body}\n\n— {hint}\n{url}"

    @staticmethod
    def _append_sender_line(body: str, subtype: str, sender: Any) -> str:
        """Footer for a reader outside the organization: who sent this.

        They have no account, so a link into the app would be a dead end; the
        sender's name and address tell them who to ask instead."""
        name = (getattr(sender, "name", None) or "").strip()
        email = (getattr(sender, "email", None) or "").strip()
        who = f"{name} ({email})" if name and email else (name or email)
        if not who:
            return body
        line = f"Sent on behalf of {who}."
        if subtype == "html":
            return f'{body}<hr><p style="color:#888;font-size:12px">{html.escape(line)}</p>'
        return f"{body}\n\n— {line}"

    # ---- attachment resolution ----

    async def resolve_attachment(
        self, spec: EmailAttachmentSpec, db, report: Any, organization: Any, user: Any = None,
        recipient: Any = _UNSET,
    ) -> Tuple[SendEmailAttachmentResult, Optional[Dict[str, Any]], Optional[str]]:
        """Resolve a single attachment spec to a fastapi-mail attachment dict.

        Returns (result, attachment_dict_or_None, temp_path_to_cleanup_or_None).
        On any failure, result.success is False with an error and the dict is None.

        ``recipient`` is the User the attachment is for (None for an address
        with no account). Identity-scoped content is rendered for THAT reader
        — their own rows, through viewer_data_policy.resolve_step_data after
        running their identity-scoped steps as them — and withheld from a
        reader with no account or no access. The report owner, a missing
        recipient, and content that is not identity-scoped all export the
        stored snapshot exactly as before.
        """
        viewer = self._attachment_viewer(report, recipient)
        if not self._reuse:
            return await self._resolve_one(spec, db, report, organization, user, viewer, {})

        # Reused across recipients: an attachment that does not depend on the
        # reader is rendered once; one with identity-scoped rows once per
        # reader. The files live until cleanup(), so no temp path is handed
        # back for the caller to delete.
        from app.services.artifact_payload import UNSCOPED

        spec_key = (spec.ref_type, str(spec.ref_id), spec.format, spec.filename)
        reader_key = "unscoped" if viewer is UNSCOPED else str(getattr(viewer, "id", None))
        hit = self._attachments.get((spec_key, None)) or self._attachments.get((spec_key, reader_key))
        if hit is None:
            meta: Dict[str, Any] = {}
            res, att_dict, temp_path = await self._resolve_one(
                spec, db, report, organization, user, viewer, meta,
            )
            if temp_path:
                self._kept_temp_paths.append(temp_path)
            hit = (res, att_dict)
            shared = meta.get("identity_scoped") is False
            self._attachments[(spec_key, None if shared else reader_key)] = hit
        res, att_dict = hit
        return res.model_copy(), att_dict, None

    async def _resolve_one(
        self, spec, db, report, organization, user, viewer, meta: Dict[str, Any],
    ) -> Tuple[SendEmailAttachmentResult, Optional[Dict[str, Any]], Optional[str]]:
        """Resolve one spec for one reader. ``meta["identity_scoped"]`` is set
        to False when the result is the same for every reader."""
        res = SendEmailAttachmentResult(ref_type=spec.ref_type, ref_id=spec.ref_id, success=False)
        try:
            if spec.ref_type in ("visualization", "query"):
                return await self._resolve_tabular(spec, db, report, organization, res, viewer=viewer, meta=meta)
            if spec.ref_type == "artifact":
                return await self._resolve_artifact(spec, db, report, res, viewer=viewer, meta=meta)
            if spec.ref_type == "file":
                meta["identity_scoped"] = False
                return await self._resolve_file(spec, db, report, organization, res, user)
            res.error = f"Unknown ref_type '{spec.ref_type}'"
            return res, None, None
        except Exception as e:
            logger.exception("Attachment resolution failed for %s %s", spec.ref_type, spec.ref_id)
            res.error = str(e)
            return res, None, None

    @staticmethod
    def _scope_ids(report: Any, organization: Any) -> Tuple[Optional[str], Optional[str]]:
        report_id = str(getattr(report, "id", "")) if report is not None else None
        org_id = str(getattr(organization, "id", "")) if organization is not None else None
        return report_id, org_id

    @staticmethod
    def _attachment_viewer(report: Any, recipient: Any) -> Any:
        """UNSCOPED (stored snapshot) unless the reader is someone other than
        the report's owner."""
        from app.services.artifact_payload import UNSCOPED

        if report is None or recipient is UNSCOPED:
            return UNSCOPED
        if recipient is not None and str(getattr(recipient, "id", "")) == str(getattr(report, "user_id", "")):
            return UNSCOPED
        return recipient

    async def _viewer_copy_ready(self, db, report: Any, viewer: Any) -> bool:
        """Run `viewer`'s identity-scoped steps as them (once per send).

        False when the reader has no account, cannot open the report, or has
        no access to its agent — identity-scoped content is then withheld."""
        if viewer is None or report is None:
            return False
        cache = self.__dict__.setdefault("_viewer_prep", {})
        key = (str(report.id), str(viewer.id))
        if key not in cache:
            from app.services.report_bursting import prepare_recipient_copy

            try:
                prep = await prepare_recipient_copy(db, str(report.id), viewer)
                cache[key] = prep.skip_reason is None
            except Exception:  # noqa: BLE001
                logger.exception("Preparing %s's copy of report %s failed", viewer.id, report.id)
                cache[key] = False
        return cache[key]

    async def _resolve_tabular(self, spec, db, report, organization, res, viewer: Any = _UNSET, meta: Optional[Dict[str, Any]] = None):
        """visualization_id / query_id -> CSV or XLSX of the underlying step data."""
        from sqlalchemy import select
        from app.models.visualization import Visualization
        from app.models.query import Query
        from app.models.step import Step
        from app.services.step_service import StepService

        report_id, org_id = self._scope_ids(report, organization)

        query: Optional[Query] = None
        title = None
        if spec.ref_type == "visualization":
            viz = await db.get(Visualization, spec.ref_id)
            if not viz or viz.artifact_release_id:  # a published dashboard's copy is not attachable here
                res.error = "Visualization not found"
                return res, None, None
            if report_id and str(viz.report_id) != report_id:
                res.error = "Visualization does not belong to this session"
                return res, None, None
            title = viz.title
            query = await db.get(Query, viz.query_id) if viz.query_id else None
        else:  # query
            query = await db.get(Query, spec.ref_id)
            if not query or query.artifact_release_id:  # a published dashboard's copy is not attachable here
                res.error = "Query not found"
                return res, None, None
            # Queries may be report-scoped or global-to-org; require one to match.
            from app.services.row_owner import query_report_id
            q_report = await query_report_id(db, query)
            q_org = str(query.organization_id) if query.organization_id else None
            if q_org is None and q_report:
                from app.models.report import Report
                owner_org = (await db.execute(
                    select(Report.organization_id).where(Report.id == q_report)
                )).scalar_one_or_none()
                q_org = str(owner_org) if owner_org else None
            # The query must belong to the sending organization, whether or
            # not it has a parent report; one with no organization at all is
            # refused.
            if org_id and q_org != org_id:
                res.error = "Query not found"
                return res, None, None
            if report_id and q_report and q_report != report_id and (not org_id or q_org != org_id):
                res.error = "Query does not belong to this session or organization"
                return res, None, None
            title = query.title

        if not query:
            res.error = "No query linked to this visualization"
            return res, None, None

        # Find the step that holds the result: default step, else latest.
        step = None
        if query.default_step_id:
            step = await db.get(Step, query.default_step_id)
        if not step:
            step = (await db.execute(
                select(Step).where(Step.query_id == query.id).order_by(Step.created_at.desc()).limit(1)
            )).scalar_one_or_none()
        if not step:
            res.error = "No executed result available to export"
            return res, None, None

        from app.services.artifact_payload import UNSCOPED
        from app.services.report_bursting import identity_scoped_step_ids

        scoped = False
        if viewer is not UNSCOPED or self._reuse:
            scoped = str(step.id) in await identity_scoped_step_ids(db, [str(step.id)])
            if meta is not None:
                meta["identity_scoped"] = scoped
        if viewer is not UNSCOPED and scoped:
            # Identity-scoped rows: the stored snapshot is the owner's slice.
            from app.services.viewer_data_policy import resolve_step_data

            if not await self._viewer_copy_ready(db, report, viewer):
                res.error = PERSONAL_DATA_WITHHELD
                return res, None, None
            resolution = await resolve_step_data(db, step, report, viewer)
            if resolution.withheld:
                res.error = PERSONAL_DATA_WITHHELD
                return res, None, None
            df = StepService.data_to_dataframe(resolution.data)
        else:
            df, _ = await StepService().export_step_to_csv(db, step.id)
        if df is None or df.empty:
            res.error = "Result is empty — nothing to export"
            return res, None, None

        fmt = spec.format if spec.format in ("csv", "xlsx") else _DEFAULT_FORMAT[spec.ref_type]
        base = spec.filename or _slugify(title or step.title or "export")
        base = re.sub(r"\.(csv|xlsx)$", "", base, flags=re.IGNORECASE)

        if fmt == "xlsx":
            buf = BytesIO()
            try:
                df.to_excel(buf, index=False)
            except Exception as e:
                res.error = f"XLSX export unavailable ({e}); try format='csv'"
                return res, None, None
            content = buf.getvalue()
        else:
            fmt = "csv"
            # utf-8-sig prepends a BOM so Excel auto-detects UTF-8 and renders
            # non-ASCII headers/values (e.g. Hebrew) correctly instead of ANSI mojibake.
            content = df.to_csv(index=False).encode("utf-8-sig")

        filename = f"{base}.{fmt}"
        temp_path = _write_temp(content, suffix=f".{fmt}")
        maintype, subtype = _MIME[fmt]
        res.filename = filename
        res.success = True
        return res, _att_dict(temp_path, filename, maintype, subtype), temp_path

    async def _resolve_artifact(self, spec, db, report, res, viewer: Any = _UNSET, meta: Optional[Dict[str, Any]] = None):
        """artifact_id -> PPTX (slides) or PDF (page)."""
        from app.models.artifact import ArtifactVersion

        report_id, _ = self._scope_ids(report, None)

        artifact = await db.get(ArtifactVersion, spec.ref_id)
        if not artifact or artifact.deleted_at is not None:
            res.error = "Artifact not found"
            return res, None, None
        if report_id and str(artifact.report_id) != report_id:
            res.error = "Artifact does not belong to this session"
            return res, None, None

        mode = (artifact.mode or "page").lower()
        default_fmt = "pptx" if mode == "slides" else "pdf"
        fmt = spec.format if spec.format in ("pptx", "pdf") else default_fmt
        base = spec.filename or _slugify(artifact.title or "artifact")
        base = re.sub(r"\.(pptx|pdf)$", "", base, flags=re.IGNORECASE)

        from app.services.artifact_payload import UNSCOPED

        scoped = False
        if viewer is not UNSCOPED or self._reuse:
            scoped = await _artifact_identity_scoped(db, artifact)
            if meta is not None:
                meta["identity_scoped"] = scoped
        personal = viewer is not UNSCOPED and scoped
        if personal and not await self._viewer_copy_ready(db, report, viewer):
            res.error = PERSONAL_DATA_WITHHELD
            return res, None, None

        if fmt == "pptx":
            if personal and (artifact.content or {}).get("slides"):
                # A legacy deck is stored as finished slide JSON with the
                # owner's numbers baked in — nothing to re-run per reader.
                res.error = PERSONAL_DATA_WITHHELD
                return res, None, None
            if mode != "slides":
                res.error = "PPTX export is only available for slides artifacts"
                return res, None, None
            slides = (artifact.content or {}).get("slides") or []
            if not slides:
                res.error = "Artifact has no slides to export"
                return res, None, None
            from app.services.pptx_export_service import PptxExportService
            buf = PptxExportService().generate_pptx(slides, title=artifact.title or "Presentation")
            content = buf.getvalue()
            filename = f"{base}.pptx"
            temp_path = _write_temp(content, suffix=".pptx")
            maintype, subtype = _MIME["pptx"]
            res.filename = filename
            res.success = True
            return res, _att_dict(temp_path, filename, maintype, subtype), temp_path

        # pdf
        from app.services.report_pdf_service import ReportPdfService
        if personal:
            import uuid as _uuid

            # This reader's own copy, under its own file name — deleted after
            # the send, and never the shared export path another reader's
            # download could pick up.
            pdf_path = await ReportPdfService().generate_for_artifact(
                str(artifact.id), viewer=viewer, out_key=f"burst-{_uuid.uuid4().hex}",
            )
            if not pdf_path or not os.path.isfile(pdf_path):
                res.error = PERSONAL_DATA_WITHHELD
                return res, None, None
            filename = f"{base}.pdf"
            maintype, subtype = _MIME["pdf"]
            res.filename = filename
            res.success = True
            return res, _att_dict(pdf_path, filename, maintype, subtype), pdf_path
        pdf_path = await ReportPdfService().generate_for_artifact(str(artifact.id))
        if not pdf_path or not os.path.isfile(pdf_path):
            res.error = "PDF generation failed"
            return res, None, None
        filename = f"{base}.pdf"
        maintype, subtype = _MIME["pdf"]
        res.filename = filename
        res.success = True
        # pdf_path is a persistent file under uploads/ — do NOT schedule it for cleanup.
        return res, _att_dict(pdf_path, filename, maintype, subtype), None

    async def _resolve_file(self, spec, db, report, organization, res, user=None):
        """file_id -> attach the uploaded file as-is.

        Mailing a file sends it outside the app, so it must be one the sender
        may see — the agent run's user, or the report owner for runs without
        one (notifications, schedules) — not merely any file id in the org."""
        from app.models.file import File
        from app.services.file_access_service import run_viewable_file_ids

        allowed = await run_viewable_file_ids(
            db, user=user, report=report, organization=organization, file_ids=[str(spec.ref_id)],
        )
        f = await db.get(File, spec.ref_id) if allowed else None
        if not f:
            res.error = "File not found"
            return res, None, None
        from app.services import storage
        if not f.path or not await storage.aensure_local(f.path):
            res.error = "File is no longer available on disk"
            return res, None, None

        filename = spec.filename or f.filename or os.path.basename(f.path)
        ctype = f.content_type or "application/octet-stream"
        if "/" in ctype:
            maintype, subtype = ctype.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        res.filename = filename
        res.success = True
        # f.path is the persistent upload — do NOT schedule it for cleanup.
        return res, _att_dict(f.path, filename, maintype, subtype), None
