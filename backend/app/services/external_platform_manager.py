import logging
import asyncio
import mimetypes
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Dict, Any, Optional, Tuple
from app.models.external_platform import ExternalPlatform
from app.models.external_user_mapping import ExternalUserMapping
from app.schemas.external_user_mapping_schema import ExternalUserMappingCreate
from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory
from app.services.platform_adapters.base_adapter import PlatformAdapter  # Add this import
from app.services.external_platform_service import ExternalPlatformService
from app.services.external_user_mapping_service import ExternalUserMappingService
from app.services.organization_service import OrganizationService
from app.services.completion_service import CompletionService
from app.services.data_source_service import DataSourceService
from app.services.whatsapp_media_strings import media_text
from app.services.voice_transcription import find_transcription_model, readable_extensions, transcribe
from app.services.platform_adapters.whatsapp_adapter import audio_extension
from app.settings.config import settings

logger = logging.getLogger(__name__)


# Sending one of these words — and nothing else — starts a fresh conversation
# report instead of continuing the current one. Matched case-insensitively after
# trimming surrounding whitespace, so "new", "New" and "  new  " all qualify but
# "new report" / "retry new" do not. Only platforms that reuse a report across
# messages (Teams 1:1, WhatsApp, Google Chat DMs) honour it; see
# _is_new_conversation_command.
NEW_REPORT_COMMANDS = {"new", "חדש"}
NEW_REPORT_COMMAND_PLATFORMS = {"teams", "whatsapp", "google_chat"}

# Photos taken from one WhatsApp message (an album can hold 100).
MAX_PHOTOS_PER_MESSAGE = 10


def _system_completion_id(created) -> "str | None":
    """The answering (system) completion's id in create_completion's result,
    started or queued; None when the result doesn't name one."""
    for completion in getattr(created, "completions", None) or []:
        if getattr(completion, "role", None) == "system" and getattr(completion, "id", None):
            return str(completion.id)
    return None


class ExternalPlatformManager:
    """Manages external platform interactions"""
    
    def __init__(self):
        self.platform_service = ExternalPlatformService()
        self.mapping_service = ExternalUserMappingService()
        self.organization_service = OrganizationService()
        self.completion_service = CompletionService()
        self.data_source_service = DataSourceService()

    async def handle_incoming_message(
        self,
        db: AsyncSession,
        platform_type: str,
        organization_id: str,
        event_data: Dict[str, Any],
        platform_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle incoming message from external platform.

        ``platform_id`` names the exact instance the webhook already matched by
        its payload key (phone_number_id / team_id / tenant_id). Passing it is
        what makes several instances of one type work: without it we fall back
        to the oldest instance of ``platform_type``, which is correct only when
        the organization has a single one.
        """

        try:
            # Resolve the instance. Prefer the one the webhook matched by key;
            # fall back to the by-type lookup for single-instance callers.
            platform = None
            if platform_id:
                platform = await self.platform_service.get_platform_by_id_raw(
                    db, platform_id, organization_id
                )
            if platform is None:
                platform = await self.platform_service.get_platform_by_type(
                    db, organization_id, platform_type
                )
            if not platform or not platform.is_active:
                return {"success": False, "error": "Platform not found or inactive"}
            
            # Create adapter
            adapter = PlatformAdapterFactory.create_adapter(platform)
            
            # Process message
            processed_data = await adapter.process_incoming_message(event_data)
            if not processed_data:
                return {"success": False, "error": "Nothing to handle in this message"}

            # Get or create user mapping
            user_mapping = await self._get_or_create_user_mapping(
                db, platform, processed_data, adapter
            )

            if not user_mapping:
                return {"success": False, "error": "User mapping not found"}
            
            if not user_mapping.is_verified:
                # Send verification message
                await self._handle_unverified_user(
                    db, adapter, processed_data, user_mapping
                )
                return {"success": True, "action": "verification_sent"}

            # The organization may ask linked people to verify again every N
            # days (Admin > Security). Until they do, nothing is answered.
            if await self._reverification_required(db, platform, adapter, processed_data, user_mapping):
                user_mapping.is_verified = False
                await db.commit()
                await self._handle_unverified_user(
                    db, adapter, processed_data, user_mapping, reverify=True
                )
                return {"success": True, "action": "reverification_sent"}

            if platform.platform_type == "whatsapp":
                await self._whatsapp_window_opened(db, user_mapping)
            
            # Process verified message
            return await self._process_verified_message(
                db, adapter, processed_data, user_mapping,
                platform_id=str(platform.id),
            )
            
        except Exception as e:
            logger.info(f"Error handling incoming message: {e}")
            return {"success": False, "error": str(e)}
    
    async def _whatsapp_window_opened(self, db: AsyncSession, user_mapping: ExternalUserMapping) -> None:
        """A verified person wrote to the bot on WhatsApp: for the next 24
        hours a business may send them free text. Record it, and send the
        broadcast messages that were waiting for it, before their own message
        is answered. Never blocks handling their message."""
        import datetime
        org_id, user_id = user_mapping.organization_id, user_mapping.app_user_id
        user_mapping.last_inbound_at = datetime.datetime.utcnow()
        await db.commit()
        if not user_id:
            return
        try:
            # Its own session: a failure here leaves this message's session
            # (and the objects it holds) untouched.
            from app.services.broadcast_service import broadcast_service
            await broadcast_service.flush_whatsapp(org_id, user_id)
        except Exception as e:  # noqa: BLE001
            logger.info(f"Broadcast WhatsApp flush failed: {e}")

    async def _reverification_required(
        self,
        db: AsyncSession,
        platform: ExternalPlatform,
        adapter: PlatformAdapter,
        processed_data: Dict[str, Any],
        user_mapping: ExternalUserMapping,
    ) -> bool:
        """True when this verified link is past its channel's re-verification
        period and the person has to sign in again.

        Slack, Teams and Google Chat identities are vouched by the workspace
        directory, so when the integration links by email the check is silent:
        the workspace still reports the linked account's email, the link is
        renewed and nobody is prompted. WhatsApp and email have no directory
        to ask, so their people get a fresh sign-in link.
        """
        import datetime as _dt
        from app.services.access_lifetime import reverification_due

        try:
            if not await reverification_due(db, user_mapping):
                return False
        except Exception as e:
            # A failed lookup must not lock everyone out of the channel.
            logger.info(f"Re-verification check failed, treating link as current: {e}")
            return False

        if (
            platform.platform_type in ("slack", "teams", "google_chat")
            and (platform.platform_config or {}).get("auto_link_by_email")
        ):
            try:
                info = await adapter.get_user_info(
                    user_mapping.external_user_id,
                    conversation_id=processed_data.get("channel_id"),
                )
                reported = ((info or {}).get("email") or "").strip().lower()
                linked = (getattr(user_mapping.user, "email", None) or "").strip().lower()
                if reported and reported == linked:
                    user_mapping.last_verified_at = _dt.datetime.utcnow()
                    await db.commit()
                    return False
            except Exception as e:
                logger.info(f"Silent re-verification failed, asking for sign-in: {e}")
        return True

    async def _get_or_create_user_mapping(
        self, 
        db: AsyncSession, 
        platform: ExternalPlatform,
        processed_data: Dict[str, Any],
        adapter: PlatformAdapter
    ) -> Optional[ExternalUserMapping]:
        """Get or create user mapping"""
        
        external_user_id = processed_data.get("external_user_id")
        if not external_user_id:
            return None
        
        # Try to find existing mapping
        mapping = await self.mapping_service.get_mapping_by_external_id(
            db, platform.organization_id, platform.platform_type, external_user_id
        )
        
        if mapping:
            return mapping

        # Get organization for the mapping service
        organization = await self.organization_service.get_organization(db, platform.organization_id, None)

        # Optional: auto-link via verified platform email (per-integration opt-in).
        # Trust model: workspace/tenant email is treated like an IdP-vouched
        # identity. Lookup ladder:
        #   1. existing member of this org with matching email -> link
        #   2. existing user (any org) + open invite to this org -> attach + link
        #   3. no user, but open invite to this org -> create user, attach, link
        #   4. no user, but this org's signup_policy admits the email domain
        #      -> create user + membership(role=auto_invite_role), link
        #   5. otherwise -> block with an "ask your admin" DM
        from app.core.auth import auto_provision_user_for_org

        auto_link_enabled = bool((platform.platform_config or {}).get("auto_link_by_email"))
        auto_linked_user = None
        auto_linked_email = None
        auto_linked_name = None
        block_message = None

        # Email is intentionally conservative: the inbound address is only as
        # trustworthy as the DMARC/DKIM verdict the poller already enforced, so
        # we auto-link to an *existing* member but never auto-provision a new
        # account from an inbound email (unlike Slack/Teams/Google Chat, whose
        # identity is vouched by the workspace IdP).
        allow_auto_provision = platform.platform_type in ("slack", "teams", "google_chat")

        # Email identity (verify-first). The From address is spoofable, so we
        # only engage senders the org already knows. A matched member is either
        # auto-verified (if auto-link is explicitly enabled) or sent a one-time
        # verification link (the default); everyone else is ignored + audited.
        # (Invite / registration-link rungs for not-yet-members are a TODO —
        # see docs/design/email-identity-and-transport.md.)
        if platform.platform_type == "email":
            matched = await self.mapping_service.find_user_by_email(
                db, platform.organization_id, external_user_id
            )
            if not matched:
                try:
                    from app.ee.audit.service import audit_service
                    await audit_service.log(
                        db=db,
                        organization_id=platform.organization_id,
                        action="email.ignored_non_member",
                        user_id=None,
                        resource_type="email_integration",
                        resource_id=str(platform.id),
                        details={
                            "from_address": external_user_id,
                            "reason": "sender is not a linked organization member",
                        },
                    )
                except Exception as e:
                    logger.info(f"Failed to audit ignored email: {e}")
                return None
            if auto_link_enabled:
                # Auto-verify: link immediately (DMARC-gated convenience).
                auto_linked_user = matched
                auto_linked_email = external_user_id
                auto_linked_name = getattr(matched, "name", None)
            # else: matched member with verify-first -> fall through to create an
            # unverified mapping; handle_incoming_message sends the verify link.

        if auto_link_enabled and platform.platform_type in ("slack", "teams", "google_chat"):
            try:
                user_info = await adapter.get_user_info(
                    external_user_id,
                    conversation_id=processed_data.get("channel_id"),
                )
                email = (user_info or {}).get("email")
                display_name = (user_info or {}).get("real_name") or (user_info or {}).get("name")
                if not email:
                    block_message = (
                        "I couldn't read your workspace email, so I can't link you "
                        "to a BOW account. Ask your admin to check the integration's "
                        "email permissions."
                    )
                else:
                    matched = await self.mapping_service.find_user_by_email(
                        db, platform.organization_id, email
                    )
                    if matched:
                        auto_linked_user = matched
                    elif allow_auto_provision:
                        provisioned = await auto_provision_user_for_org(
                            db, platform.organization_id, email, name=display_name
                        )
                        if provisioned:
                            auto_linked_user = provisioned
                        else:
                            block_message = (
                                f"Your email {email} isn't linked to a BOW account "
                                f"in this workspace. Ask your admin to invite you, "
                                f"then try again."
                            )
                    else:
                        block_message = (
                            f"Your email {email} isn't linked to a BOW "
                            f"account in this workspace. Ask your admin to invite "
                            f"you, then email again."
                        )
                    if auto_linked_user:
                        auto_linked_email = email
                        auto_linked_name = display_name
            except Exception as e:
                logger.info(f"Auto-link by email failed, falling back to verification: {e}")

        if block_message:
            # Email from a non-member: ignore it (no reply — avoid backscatter to
            # possibly-spoofed senders) and record it in the audit trail.
            if platform.platform_type == "email":
                try:
                    from app.ee.audit.service import audit_service
                    await audit_service.log(
                        db=db,
                        organization_id=platform.organization_id,
                        action="email.ignored_non_member",
                        user_id=None,
                        resource_type="email_integration",
                        resource_id=str(platform.id),
                        details={
                            "from_address": external_user_id,
                            "reason": "sender is not a linked organization member",
                        },
                    )
                except Exception as e:
                    logger.info(f"Failed to audit ignored email: {e}")
                return None
            try:
                await adapter.send_dm(external_user_id, block_message)
            except Exception as e:
                logger.info(f"Failed to send block DM: {e}")
            return None

        mapping_data = ExternalUserMappingCreate(
            platform_type=platform.platform_type,
            external_user_id=external_user_id,
            external_email=auto_linked_email,
            external_name=auto_linked_name,
            app_user_id=auto_linked_user.id if auto_linked_user else None,
            is_verified=bool(auto_linked_user),
        )

        try:
            # Pass the platform ID to the create_mapping method
            mapping = await self.mapping_service.create_mapping(db, organization, mapping_data, platform.id)
            if auto_linked_user:
                # Refetch ORM row to stamp last_verified_at
                orm_mapping = await self.mapping_service.get_mapping_by_external_id(
                    db, platform.organization_id, platform.platform_type, external_user_id
                )
                if orm_mapping:
                    import datetime as _dt
                    orm_mapping.last_verified_at = _dt.datetime.utcnow()
                    await db.commit()
                try:
                    await adapter.send_dm(
                        external_user_id,
                        f"You've been auto-linked to BOW account {auto_linked_email}. "
                        f"If this isn't you, contact your admin.",
                    )
                except Exception as e:
                    logger.info(f"Failed to send auto-link notice DM: {e}")
            return mapping
        except Exception as e:
            logger.info(f"Error creating mapping: {e}")
            return None
    
    async def _handle_unverified_user(
        self, 
        db: AsyncSession, 
        adapter: PlatformAdapter,
        processed_data: Dict[str, Any],
        user_mapping: ExternalUserMapping,
        reverify: bool = False,
    ):
        """Handle unverified user - send verification link.

        ``reverify``: the person was linked before and the link aged out, so
        the message says "sign in again" instead of introducing the bot."""
        # Get organization for the mapping service
        organization = await self.organization_service.get_organization(db, user_mapping.organization_id, None)
        
        # Generate verification token
        token = await self.mapping_service.generate_verification_token(
            db, user_mapping.id, organization
        )

        # Send verification message with link
        await adapter.send_verification_message(
            processed_data.get("channel_id"),
            None,  # No email needed
            token,
            reverify=reverify,
        )

    @staticmethod
    def _is_new_conversation_command(platform_type: str, text: str) -> bool:
        """Return True when the whole message is a single "start fresh" keyword.

        Only the exact word (e.g. "new" / "חדש") counts — "new report" or
        "retry new" are ordinary prompts, not commands — and only on platforms
        that otherwise reuse a report across messages (Teams 1:1, WhatsApp),
        where the user has no other way to break out of the running report.
        """
        if platform_type not in NEW_REPORT_COMMAND_PLATFORMS:
            return False
        if not text:
            return False
        return text.strip().lower() in NEW_REPORT_COMMANDS

    async def _get_session_max_age_hours(
        self,
        db: AsyncSession,
        organization_id: str,
        platform_type: str,
    ) -> int:
        """Return the org-configured conversation reuse window, in hours.

        Reads ``{platform_type}_session_max_age_hours`` from the org's settings
        (editable on the Channels settings page), falling back to the schema
        default (Teams: 120h, WhatsApp: 24h) when unset or invalid.
        """
        from app.models.organization_settings import OrganizationSettings
        from app.schemas.organization_settings_schema import OrganizationSettingsConfig
        from sqlalchemy import select

        key = f"{platform_type}_session_max_age_hours"
        default = getattr(OrganizationSettingsConfig(), key)
        try:
            result = await db.execute(
                select(OrganizationSettings)
                .filter(OrganizationSettings.organization_id == organization_id)
            )
            org_settings = result.scalar_one_or_none()
            value = org_settings.get_config(key, default) if org_settings else default
            # Tolerate FeatureConfig-shaped storage ({'value': N, ...}).
            if isinstance(value, dict):
                value = value.get("value")
            hours = int(value)
        except Exception:
            # The reuse window is auxiliary — never let its lookup break
            # message handling.
            return default
        return hours if hours > 0 else default

    async def _get_announce_new_report(
        self,
        db: AsyncSession,
        organization_id: str,
        platform_type: str,
    ) -> bool:
        """Return whether the org wants the "new conversation report" announcement.

        Reads ``{platform_type}_announce_new_report`` from the org's settings
        (editable in each channel's integration modal), defaulting to the schema
        default (True) when unset or invalid. WhatsApp has no such setting — the
        announcement is never sent there.
        """
        from app.models.organization_settings import OrganizationSettings
        from app.schemas.organization_settings_schema import OrganizationSettingsConfig
        from sqlalchemy import select

        key = f"{platform_type}_announce_new_report"
        default = getattr(OrganizationSettingsConfig(), key, True)
        try:
            result = await db.execute(
                select(OrganizationSettings)
                .filter(OrganizationSettings.organization_id == organization_id)
            )
            org_settings = result.scalar_one_or_none()
            value = org_settings.get_config(key, default) if org_settings else default
            # Tolerate FeatureConfig-shaped storage ({'value': b, ...}).
            if isinstance(value, dict):
                value = value.get("value")
            if not isinstance(value, bool):
                return default
        except Exception:
            # The announcement is auxiliary — never let its lookup break
            # message handling.
            return default
        return value

    @staticmethod
    async def _reply_rate_limited(adapter, processed_data, user_mapping, channel_id, channel_type,
                                  thread_ts, limited) -> dict:
        """Answer a prompt refused by the per-user prompt rate limit in the
        conversation it came from, and stop (no report, no run)."""
        platform_type = processed_data.get("platform_type", "slack")
        if platform_type in ("teams", "email", "google_chat", "whatsapp"):
            response_channel = channel_id
        else:
            response_channel = channel_id if channel_type == "channel" else None
        try:
            await adapter.send_dm_in_thread(
                user_mapping.external_user_id, f"> {limited.message}", thread_ts,
                channel_id=response_channel,
            )
        except Exception as e:  # noqa: BLE001 — the refusal stands either way
            logger.info(f"{platform_type.upper()}: rate-limit reply failed: {e}")
        return {
            "success": False,
            "action": "rate_limited",
            "user_id": user_mapping.app_user_id,
            "retry_after": limited.retry_after,
            "thread_ts": thread_ts,
        }

    @staticmethod
    async def _download_photos(adapter, media: list, message_text: str, org_locale: Optional[str]):
        """Fetch a message's photos: ``(attachments, notes)``, the notes telling
        the agent which photos are missing."""
        wanted = media[:MAX_PHOTOS_PER_MESSAGE]
        fetched = await asyncio.gather(*(adapter.download_media(m.get("id")) for m in wanted))
        photos = [
            {
                "filename": f"whatsapp-photo-{n}{mimetypes.guess_extension(content_type) or ''}",
                "content": content, "content_type": content_type,
            }
            for n, (content, content_type) in enumerate((f for f in fetched if f), start=1)
        ]
        notes = []
        if len(photos) < len(wanted):
            notes.append(media_text("some_failed", message_text, org_locale, n=len(wanted) - len(photos)))
        if len(media) > len(wanted):
            notes.append(media_text(
                "too_many", message_text, org_locale,
                n=len(media) - len(wanted), limit=MAX_PHOTOS_PER_MESSAGE,
            ))
        return photos, notes

    @staticmethod
    async def _transcribe_voice(adapter, model, audio: list) -> list:
        """What was said in each voice message, in order; the ones that could
        not be downloaded or transcribed are left out."""
        async def one(item):
            content = await adapter.download_audio(item.get("id"))
            if not content:
                return None
            filename = f"voice.{audio_extension(item.get('mime_type'))}"
            return await transcribe(model, content, filename, usage_scope="voice_message")

        return [t for t in await asyncio.gather(*(one(a) for a in audio)) if t]

    @staticmethod
    def _org_locale(organization) -> Optional[str]:
        """The org's configured locale, or None. Reads the already-loaded
        settings, so it adds nothing to the message's response time."""
        from app.dependencies import _locale_from_org
        try:
            return _locale_from_org(organization)
        except Exception:
            # Only picks the progress bubble's language — never let it break
            # message handling.
            return None

    async def _find_recent_platform_report(
        self,
        db: AsyncSession,
        organization_id: str,
        user_id: str,
        platform_id: str,
        max_age_hours: int,
    ) -> Optional[Any]:
        """Return the user's most recent report for a platform within the window.

        Report-level (rather than completion-level) lookup, so a freshly created
        report with no completions yet — e.g. one started by a "new" command —
        is still picked up by the next message.
        """
        from app.models.report import Report
        from sqlalchemy import select, and_
        import datetime

        cutoff = datetime.datetime.utcnow() - datetime.timedelta(hours=max_age_hours)
        result = await db.execute(
            select(Report)
            .filter(
                and_(
                    Report.external_platform_id == platform_id,
                    Report.organization_id == organization_id,
                    Report.user_id == user_id,
                    Report.created_at >= cutoff,
                    Report.status != "archived",
                )
            )
            .order_by(Report.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def _apply_agent_scope(
        self,
        db: AsyncSession,
        platform_id: str,
        data_source_ids: list,
        routing_channel_id: Optional[str] = None,
    ) -> list:
        """Narrow a data-source list to the resolved agent scope.

        ``routing_channel_id`` selects the scope: a channel's own rows win, else
        the ``""`` connection-default rows, else nothing. If the resolved scope
        is empty, the list is returned unchanged (pre-existing behavior).
        Otherwise it is intersected with the scoped agents — the scope can only
        *narrow* what the user already has access to, never widen it, since
        ``data_source_ids`` was already built from the user's accessible agents.
        Order is preserved.
        """

        scope = await self.platform_service.resolve_scope_agent_ids(
            db, platform_id, routing_channel_id
        )
        if scope is None:
            return data_source_ids
        permitted = [dsid for dsid in data_source_ids if str(dsid) in scope]
        if not permitted:
            from fastapi import HTTPException
            raise HTTPException(403, "No available agents in this channel")
        return permitted

    async def _get_or_create_conversation_report(
        self,
        db: AsyncSession,
        organization: Any,
        user: Any,
        user_mapping: ExternalUserMapping,
        channel_type: str = None,
        force_new: bool = False,
        max_age_hours: Optional[int] = None,
        platform_id: Optional[str] = None,
        routing_channel_id: Optional[str] = None,
    ) -> Tuple[Any, bool]:
        """
        Get a report for a user if one from the platform exists within the reuse
        window (``max_age_hours``, WhatsApp only — defaults to 24h when not
        passed), otherwise create a new one.

        ``platform_id`` is the instance the message arrived on. A user mapping
        is shared across every instance of a type (it is keyed by the external
        user id), so ``user_mapping.platform_id`` only names the instance the
        user first used. Reuse and agent scope must follow the arrival instance.

        For channel mentions (channel_type="channel"), only public data sources are used.
        For DMs (channel_type="im" or None), user's accessible data sources are used
        (public + private data sources the user has membership to).

        Returns a tuple of (report, created).
        """
        from app.models.report import Report
        from app.services.report_service import ReportService
        from app.schemas.report_schema import ReportCreate
        from sqlalchemy import select, and_
        import datetime

        report_service = ReportService()
        instance_id = platform_id or user_mapping.platform_id

        # Find a recent report for this user from the same platform
        platform_name = user_mapping.platform_type.capitalize()

        # WhatsApp has no native threading or a stable conversation id, so reuse
        # the user's most recent report within the org-configured window
        # (default 24h; mirrors Teams' per-conversation reuse). Other platforms
        # mint a fresh report per top-level message and rely on thread replies
        # for continuation.
        if user_mapping.platform_type == "whatsapp" and not force_new:
            reuse_cutoff = datetime.datetime.utcnow() - datetime.timedelta(
                hours=max_age_hours if max_age_hours else 24
            )
            result = await db.execute(
                select(Report)
                .filter(
                    and_(
                        Report.external_platform_id == instance_id,
                        Report.organization_id == organization.id,
                        Report.user_id == user.id,
                        Report.created_at >= reuse_cutoff,
                        Report.status != "archived",
                    )
                )
                .order_by(Report.created_at.desc())
                .limit(1)
            )
            report = result.scalar_one_or_none()
            if report:
                return report, False

        # If no recent report, create a new one
        # For channel mentions, only use public data sources (visible to everyone in the channel)
        # For DMs, use all data sources the user has access to (public + private with membership)
        platform_type = user_mapping.platform_type
        if channel_type == "channel":
            data_sources = await self.data_source_service.get_public_data_sources(db, organization, channel=platform_type)
        else:
            # DM: user gets public + private data sources they have access to
            data_sources = await self.data_source_service.get_active_data_sources(db, organization, user, channel=platform_type)

        data_source_ids = await self._apply_agent_scope(
            db, instance_id,
            [data_source.id for data_source in data_sources],
            routing_channel_id=routing_channel_id,
        )
        report_create_data = ReportCreate(
            title=f"Chat with {user.name} via {platform_name}",
            data_sources=data_source_ids,
            external_platform_id=instance_id
        )

        report = await report_service.create_report(
            db=db,
            report_data=report_create_data,
            current_user=user,
            organization=organization
        )

        return report, True

    async def _find_report_by_thread_ts(
        self,
        db: AsyncSession,
        organization_id: str,
        user_id: str,
        thread_ts: str,
        platform_type: str = "slack",
        max_age_days: int = None,
    ) -> Optional[Any]:
        """
        Find an existing report by looking up completions with the given thread_ts.
        If max_age_days is set, only matches completions created within that window.
        Returns the report if found, None otherwise.
        """
        from app.models.completion import Completion
        from app.models.report import Report
        from sqlalchemy import select
        import datetime

        # Find the most recent completion with this thread_ts
        filters = [
            Completion.external_thread_ts == thread_ts,
            Completion.external_platform == platform_type,
        ]
        if max_age_days is not None:
            cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=max_age_days)
            filters.append(Completion.created_at >= cutoff)

        stmt = (
            select(Completion)
            .where(*filters)
            .order_by(Completion.created_at.desc())
            .limit(1)
        )
        result = await db.execute(stmt)
        completion = result.scalar_one_or_none()

        if completion:
            # Verify the report belongs to this org and user
            report_stmt = select(Report).where(
                Report.id == completion.report_id,
                Report.organization_id == organization_id,
                Report.user_id == user_id,
                # A deleted conversation is not continued: the reply starts a new one.
                Report.status != "archived",
            )
            report_result = await db.execute(report_stmt)
            return report_result.scalar_one_or_none()

        return None

    async def _process_verified_message(
        self,
        db: AsyncSession,
        adapter: PlatformAdapter,
        processed_data: Dict[str, Any],
        user_mapping: ExternalUserMapping,
        platform_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Process message from verified user.

        ``platform_id`` is the instance the message arrived on; it drives report
        reuse and agent scope (see ``_get_or_create_conversation_report``).
        """
        instance_id = platform_id or user_mapping.platform_id

        # Get user and organization
        user = await self.mapping_service.get_user_by_id(db, user_mapping.app_user_id)
        if not user:
            return {"success": False, "error": "User not found"}

        organization = await self.organization_service.get_organization(db, user_mapping.organization_id, None)
        if not organization:
            return {"success": False, "error": "Organization not found"}

        # Membership invariant: a verified external mapping is not a standing
        # grant. If the linked user has since been removed from the org, stop
        # honoring their messages — unverify the mapping (so the next message
        # re-runs the link/verify flow) and tell them to ask their admin.
        # Deactivation counts as removal: SCIM deprovisions by clearing
        # ``is_active`` and keeps the membership row, so the binding alone
        # would keep answering a deprovisioned person.
        from app.core.permission_resolver import principal_can_act_in_org
        if not await principal_can_act_in_org(db, user, str(organization.id)):
            user_mapping.is_verified = False
            await db.commit()
            try:
                await adapter.send_dm(
                    user_mapping.external_user_id,
                    "Your access to this workspace has been revoked. "
                    "Ask your admin to re-invite you if this is a mistake.",
                )
            except Exception as e:
                logger.info(f"Failed to send access-revoked DM: {e}")
            return {"success": False, "error": "User is not a member of this organization"}

        # An app user uses the apps shared with them, not the workspace: the
        # chat platforms are the workspace (they start reports).
        from app.core.workspace_access import has_workspace_access
        if not await has_workspace_access(db, user, str(organization.id)):
            try:
                await adapter.send_dm(
                    user_mapping.external_user_id,
                    "Your account can use the apps shared with you, but not this workspace. "
                    "Ask your admin for full access.",
                )
            except Exception as e:
                logger.info(f"Failed to send no-workspace-access DM: {e}")
            return {"success": False, "error": "Workspace access is required"}

        # The message is handled as this member in this organization.
        from app.core.request_org import set_request_organization_id
        set_request_organization_id(str(organization.id))

        # Extract thread context from processed data
        thread_ts = processed_data.get("thread_ts")
        message_ts = processed_data.get("message_ts")
        channel_id = processed_data.get("channel_id")
        channel_type = processed_data.get("channel_type")
        # Stable per-channel key for agent routing (Slack event.channel / Teams
        # channelData.channel.id). Distinct from channel_id, which is the reply
        # target. Only set by adapters that support channel->agent routing;
        # None elsewhere, which resolves to the connection default.
        routing_channel_id = processed_data.get("routing_channel_id")
        is_thread_reply = processed_data.get("is_thread_reply", False)

        # Discover-on-traffic: remember channels the bot is used in so the
        # settings UI can offer a channel->agent picker. Best-effort — must
        # never break message handling. If the adapter can resolve a human
        # channel name (Slack's conversations.info), hand that resolver in so a
        # freshly discovered channel is labelled ``#sales`` instead of its id;
        # it is consulted only once per channel (see record_seen_channel).
        if routing_channel_id:
            try:
                name_fetcher = getattr(adapter, "get_channel_info", None)

                async def _resolve_channel_name(cid):
                    # Pass the processed message so platform resolvers can read
                    # what they need (Teams uses teams_team_id + service_url;
                    # Slack ignores it). Resolved once per channel — see
                    # record_seen_channel.
                    info = await name_fetcher(cid, processed_data)
                    return (info or {}).get("name")

                await self.platform_service.record_seen_channel(
                    db,
                    organization.id,
                    user_mapping.platform_id,
                    routing_channel_id,
                    name=processed_data.get("channel_name"),
                    channel_type=channel_type,
                    name_fetcher=_resolve_channel_name if name_fetcher else None,
                )
            except Exception as e:
                logger.info(f"record_seen_channel failed (non-fatal): {e}")

        # A video or other type the agent can't read (a voice message too, when
        # the organization has no transcription model): say so instead of
        # leaving the person without an answer. Not a prompt, so not counted.
        media = processed_data.get("media") or []
        audio = processed_data.get("audio") or []
        voice_model = await find_transcription_model(db, organization.id) if audio else None
        # Only what the chosen model's provider reads (M4A is not for all).
        readable = readable_extensions(voice_model) if voice_model else frozenset()
        audio = [a for a in audio if audio_extension(a.get("mime_type")) in readable]
        unreadable = processed_data.get("unsupported_types") or processed_data.get("audio")
        if unreadable and not media and not audio and not processed_data.get("message_text"):
            await adapter.send_dm_in_thread(
                user_mapping.external_user_id,
                media_text("unsupported", None, self._org_locale(organization)),
                thread_ts, channel_id=channel_id,
            )
            return {
                "success": True, "action": "unsupported_message_type",
                "user_id": user_mapping.app_user_id, "thread_ts": thread_ts,
            }

        # Per-user prompt rate limit (AI settings): refuse before any report is
        # created, and tell the person why in their own thread. The prompt is
        # counted when its completion is created below.
        from app.services.rate_limit_service import RateLimitExceeded, precheck_prompt_rate_limit
        try:
            await precheck_prompt_rate_limit(db, organization, user)
        except RateLimitExceeded as limited:
            return await self._reply_rate_limited(
                adapter, processed_data, user_mapping, channel_id, channel_type, thread_ts, limited,
            )

        # Voice messages: what was said becomes the text of the message, after
        # the rate limit (transcribing costs money) and before anything reads it.
        if audio:
            from app.ai.llm.usage_attribution import usage_attribution
            with usage_attribution(organization_id=organization.id, user_id=user.id):
                spoken = await self._transcribe_voice(adapter, voice_model, audio)
            if not spoken and not media and not processed_data.get("message_text"):
                await adapter.send_dm_in_thread(
                    user_mapping.external_user_id,
                    media_text("voice_failed", None, self._org_locale(organization)),
                    thread_ts, channel_id=channel_id,
                )
                return {
                    "success": False, "action": "voice_transcription_failed",
                    "user_id": user_mapping.app_user_id, "thread_ts": thread_ts,
                }
            processed_data["message_text"] = "\n".join(
                t for t in [processed_data.get("message_text"), *spoken] if t
            )

        # Add eyes reaction to show we're processing. Not on WhatsApp: there the
        # blue ticks and "typing…" say it (whatsapp_typing puts 👀 on only when
        # the indicator can't show), and each reaction can buzz the phone.
        if channel_id and message_ts and processed_data.get("platform_type") != "whatsapp":
            platform_label = processed_data.get("platform_type", "slack").upper()
            logger.info(f"{platform_label}: Adding eyes reaction to channel={channel_id}, message_ts={message_ts}")
            result = await adapter.add_reaction(channel_id, message_ts, "eyes")
            logger.info(f"{platform_label}: Eyes reaction result: {result}")

        # Determine report: Thread reply -> find existing, Top-level -> create new
        report = None
        created = False

        platform_type = processed_data.get("platform_type", "slack")
        message_text = processed_data.get("message_text") or ""

        # A lone "new"/"חדש" message is a command to start a fresh report, not a
        # prompt — only on platforms that otherwise keep reusing one report
        # (Teams 1:1, WhatsApp), where the user has no other way out. Force-create
        # the report, confirm it, and stop: there's no question to answer yet, so
        # we don't create a completion. The next message reuses this fresh report.
        if not media and self._is_new_conversation_command(platform_type, message_text):
            report, _ = await self._get_or_create_conversation_report(
                db, organization, user, user_mapping, channel_type, force_new=True,
                platform_id=instance_id,
                routing_channel_id=routing_channel_id,
            )
            report_url = f"{settings.bow_config.base_url}/reports/{report.id}"
            if platform_type == "teams":
                report_link = f"[{report.title}]({report_url})"
            elif platform_type == "google_chat":
                report_link = f"<{report_url}|{report.title}>"
            else:  # whatsapp
                report_link = f"{report.title} ({report_url})"
            await adapter.send_dm_in_thread(
                user_mapping.external_user_id,
                f"> I've started a new conversation report for you: {report_link}",
                thread_ts,
                channel_id=channel_id,
            )
            return {
                "success": True,
                "action": "new_conversation_started",
                "user_id": user_mapping.app_user_id,
                "report_id": str(report.id),
                "thread_ts": thread_ts,
            }

        # Photos: fetch them now that the sender is known and allowed to ask, and
        # before a report is created for a message that turns out to be empty.
        if media:
            photos, photo_notes = await self._download_photos(
                adapter, media, message_text, self._org_locale(organization),
            )
            if not photos and not message_text:
                await adapter.send_dm_in_thread(
                    user_mapping.external_user_id,
                    media_text("download_failed", None, self._org_locale(organization)),
                    thread_ts, channel_id=channel_id,
                )
                if channel_id and message_ts:
                    await adapter.remove_reaction(channel_id, message_ts, "eyes")
                    await adapter.add_reaction(channel_id, message_ts, "x")
                return {
                    "success": False, "action": "media_download_failed",
                    "user_id": user_mapping.app_user_id, "thread_ts": thread_ts,
                }
            processed_data["attachments"] = photos
            message_text = "\n\n".join([
                message_text or media_text("photo_only", None, self._org_locale(organization)),
                *photo_notes,
            ])

        # A reply to a broadcast message (Slack thread on the DM we sent, or an
        # email whose In-Reply-To/References root is the broadcast's
        # Message-ID): continue that recipient's broadcast conversation, or
        # start one with the delivery attached (docs/design/broadcasts-plan.md
        # §3b). Only the recipient themself is matched; anyone else falls
        # through to the normal flow.
        broadcast_delivery = None
        if thread_ts and platform_type in ("slack", "email"):
            try:
                from app.services.broadcast_service import broadcast_service
                broadcast_delivery = await broadcast_service.match_reply(db, organization.id, platform_type, thread_ts)
                if broadcast_delivery is not None and broadcast_delivery.user_id != str(user.id):
                    broadcast_delivery = None
                if broadcast_delivery is not None:
                    prior = await broadcast_service.reports_for_delivery(db, broadcast_delivery.id, user.id)
                    if prior:
                        from app.models.report import Report as _Report
                        report = await db.get(_Report, prior[0])
                    if not report:
                        report, _ = await self._get_or_create_conversation_report(
                            db, organization, user, user_mapping, channel_type, force_new=True,
                            platform_id=instance_id, routing_channel_id=routing_channel_id,
                        )
                        await broadcast_service.attach_to_report(db, broadcast_delivery, report.id, str(user.id), platform_type)
            except Exception as e:  # noqa: BLE001
                logger.info(f"Broadcast reply matching failed: {e}")
                broadcast_delivery = None

        if report is not None:
            pass
        elif platform_type in ("teams", "google_chat") and channel_type == "personal":
            # Teams 1:1 chats have no threading, and Google Chat DMs thread
            # per-message (each new plain message starts its own thread, so
            # thread-keyed continuation would mint a report per message).
            # Both instead reuse the user's most recent report within the
            # org-configured window (default 120h / 5 days; older ones start
            # fresh). This is report-level rather than keyed on a completion's
            # thread_ts, so a report just started by a "new" command — which
            # has no completion yet — is still the one this next message
            # continues.
            report = await self._find_recent_platform_report(
                db, organization.id, user.id, instance_id,
                max_age_hours=await self._get_session_max_age_hours(
                    db, organization.id, platform_type
                ),
            )
        elif is_thread_reply and thread_ts and platform_type != "whatsapp":
            # This is a reply in an existing thread - find the associated report.
            # WhatsApp is excluded: its thread_ts is the (per-message) inbound id,
            # not a stable conversation key, so it reuses by 24h window instead.
            report = await self._find_report_by_thread_ts(
                db, organization.id, user.id, thread_ts,
                platform_type=platform_type,
            )

        if not report:
            # Create a new report (either top-level message or thread not found)
            # Pass channel_type to determine data source filtering:
            # - channel: only public data sources
            # - im/DM: public + user's private data sources
            # Only WhatsApp reuses by time window inside, so only it needs the
            # org-configured hours.
            wa_max_age_hours = (
                await self._get_session_max_age_hours(db, organization.id, "whatsapp")
                if platform_type == "whatsapp"
                else None
            )
            report, created = await self._get_or_create_conversation_report(
                db, organization, user, user_mapping, channel_type,
                max_age_hours=wa_max_age_hours,
                platform_id=instance_id,
                routing_channel_id=routing_channel_id,
            )

            if created and platform_type != "whatsapp" and await self._get_announce_new_report(
                db, organization.id, platform_type
            ):
                # WhatsApp intentionally skips the "new report" announcement — with
                # 24h report reuse it would only fire on the first message of a
                # window, and the URL adds noise to a 1:1 chat. Other platforms
                # send it unless the org turned off {platform}_announce_new_report
                # in the channel's integration settings.
                report_url = f"{settings.bow_config.base_url}/reports/{report.id}"
                # Send the "new report" message in the thread
                # For channel mentions, respond in the channel; for DMs, open a DM
                # Slack DMs: None (adapter opens DM by user_id)
                # Teams: always use conversation ID (required for all Teams messages)
                if processed_data.get("platform_type") in ("teams", "email", "google_chat"):
                    # Teams requires the conversation id; email routes by the
                    # sender address (which is the channel_id for email);
                    # Google Chat always replies to the originating space.
                    response_channel = channel_id
                else:
                    response_channel = channel_id if channel_type == "channel" else None
                # Format link based on platform (Slack uses <url|text>, Teams uses
                # markdown, email is plain text).
                if processed_data.get("platform_type") == "teams":
                    report_link = f"[{report.title}]({report_url})"
                elif processed_data.get("platform_type") == "email":
                    report_link = f"{report.title} ({report_url})"
                else:
                    report_link = f"<{report_url}|{report.title}>"

                await adapter.send_dm_in_thread(
                    user_mapping.external_user_id,
                    f"> I've started a new conversation report for you: {report_link}",
                    thread_ts,
                    channel_id=response_channel
                )

        # A WhatsApp message right after a broadcast message we sent there is
        # about it: attach that delivery so the agent answers with it in view.
        if platform_type == "whatsapp" and report is not None:
            try:
                from app.services.broadcast_service import broadcast_service
                await broadcast_service.attach_recent_whatsapp(organization.id, str(user.id), str(report.id))
            except Exception as e:  # noqa: BLE001
                logger.info(f"Broadcast WhatsApp attach failed: {e}")

        # Teams reuses a single report per 1:1 conversation for up to the
        # org-configured window (default 5 days), so
        # a reused report can outlive changes to the user's data-source access:
        # grants made after creation wouldn't appear, and revocations would still
        # be queryable from the stale snapshot. Re-sync the report's attached
        # sources to the user's current set on each message — for Teams and
        # WhatsApp, both of which reuse a report across messages (Slack DMs/
        # channels mint a fresh report per top-level message) and only when
        # reusing an existing report (a freshly created one is already current).
        if report is not None and not created:
            from app.services.report_service import ReportService
            if channel_type == "channel":
                fresh = await self.data_source_service.get_public_data_sources(db, organization, channel=platform_type)
            else:
                fresh = await self.data_source_service.get_active_data_sources(db, organization, user, channel=platform_type)
            fresh_ids = await self._apply_agent_scope(
                db, instance_id, [str(ds.id) for ds in fresh],
                routing_channel_id=routing_channel_id,
            )
            await ReportService().set_data_sources_for_report(
                db, report, fresh_ids, user, organization
            )
            await db.commit()

        # Ingest inbound attachments (email files, WhatsApp photos) as report
        # files so the agent can read them. They surface via report.files in
        # context; create_completion links photos to the message they came with.
        attachments = processed_data.get("attachments") or []
        attachments_skipped = processed_data.get("attachments_skipped") or []
        saved_names = []
        if attachments and platform_type in ("email", "whatsapp"):
            from app.services.file_service import FileService
            file_service = FileService()
            for att in attachments:
                try:
                    saved = await file_service.save_bytes_as_file(
                        db,
                        att.get("content"),
                        att.get("filename"),
                        att.get("content_type"),
                        user,
                        organization,
                        report_id=str(report.id),
                    )
                    saved_names.append(saved.filename)
                except Exception as e:
                    logger.info(f"Failed to save {platform_type} attachment {att.get('filename')}: {e}")

        # Note attached / skipped files in the prompt so the agent is aware.
        note_lines = []
        if saved_names and platform_type != "whatsapp":  # photos show on the message itself
            note_lines.append("Attached file(s): " + ", ".join(saved_names))
        if attachments_skipped:
            note_lines.append(
                f"(skipped {len(attachments_skipped)} attachment(s) over the size limit: "
                + ", ".join(s.get("filename", "?") for s in attachments_skipped) + ")"
            )
        if note_lines:
            message_text = (message_text + "\n\n" + "\n".join(note_lines)).strip()

        # Create completion data
        from app.schemas.completion_v2_schema import CompletionCreate, PromptSchema

        completion_data = CompletionCreate(
            prompt=PromptSchema(
                content=message_text,
                widget_id=None,
                step_id=None,
                mentions=[
                    {'name': 'MEMORY', 'items': []},
                    {'name': 'FILES', 'items': []},
                    {'name': 'DATA SOURCES', 'items': []}
                ],
                platform=platform_type,
            )
        )

        # Teams 1:1: show a progress bubble while the agent works (Teams only
        # streams in personal chats). Opened after any "new report" notice so
        # that notice stays above it, and in the background so the run starts
        # without waiting on Teams.
        teams_bubble = platform_type == "teams" and channel_type == "personal"
        if teams_bubble:
            from app.services.platform_adapters import teams_stream
            teams_stream.start_run(
                adapter, channel_id, message_text, self._org_locale(organization),
            )

        # WhatsApp: show "typing…" while the agent works (falls back to a 👀
        # reaction if WhatsApp refuses the indicator).
        typing_run = None
        if platform_type == "whatsapp" and channel_id and message_ts:
            from app.services.platform_adapters import whatsapp_typing
            typing_run = whatsapp_typing.start_run(
                adapter, adapter.phone_number_id(), channel_id, message_ts,
            )

        # Create completion with thread context (background=True to avoid blocking the webhook)
        try:
            created = await self.completion_service.create_completion(
                db=db,
                report_id=str(report.id),
                completion_data=completion_data,
                current_user=user,
                organization=organization,
                background=True,
                external_user_id=user_mapping.external_user_id,
                external_platform=user_mapping.platform_type,
                external_thread_ts=thread_ts,
                external_message_ts=message_ts,
                external_channel_id=channel_id,
                external_channel_type=channel_type
            )
        except Exception as e:
            if teams_bubble:
                teams_stream.abort_run(channel_id)
            if typing_run:
                whatsapp_typing.abort_run(typing_run)
            if isinstance(e, RateLimitExceeded):
                # Lost a race with another message of the same person after
                # the precheck above passed.
                return await self._reply_rate_limited(
                    adapter, processed_data, user_mapping, channel_id, channel_type, thread_ts, e,
                )
            raise
        if typing_run:
            # Only this run's own end stops its indicator from here on.
            whatsapp_typing.bind_run(typing_run, _system_completion_id(created))


        return {
            "success": True,
            "action": "message_processed",
            "user_id": user_mapping.app_user_id,
            "message": processed_data.get("message_text"),
            "thread_ts": thread_ts
        }
