from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from fastapi import HTTPException, UploadFile
from sqlalchemy.orm.attributes import flag_modified

from app.models.organization import Organization
from app.models.user import User
from app.models.organization_settings import OrganizationSettings
from app.ee.license import has_feature
from app.services.rate_limit_service import RATE_LIMIT_SETTING_KEYS, normalize_rate_limit
from app.services.retention.settings import (
    ENTERPRISE_RETENTION_KEYS, RETENTION_KEYS, RETENTION_LICENSE_FEATURE, normalize_setting as normalize_retention,
)
from app.schemas.organization_settings_schema import (
    OrganizationSettingsUpdate,
    OrganizationSettingsConfig,
    OrganizationSettingsSchema,
    FeatureConfig,
    FeatureState,
    SignupPolicySchema,
    DefaultMemberRoleSchema,
    NotifyRecipientPolicySchema,
)
from datetime import datetime
from typing import Optional
import logging
import os
import hashlib
from PIL import Image
from io import BytesIO
from app.ee.audit.service import audit_service
from app.core.telemetry import telemetry
from app.data_sources.fast import limits as fast_limits
from app.services import access_lifetime
from app.ai.data_preview import PREVIEW_CELL_CHARS_MAX, PREVIEW_CELL_CHARS_MIN, PREVIEW_CELL_CHARS_SETTING

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # names used only in annotations
    from app.schemas.organization_settings_schema import EntraProfileSyncConfig, GoogleProfileSyncConfig

logger = logging.getLogger(__name__)


# Config keys the generic PUT /organization/settings may not write.
# default_member_role decides what every future member gets (it may be admin),
# so it stays behind its full_admin_access endpoint.
PROTECTED_CONFIG_KEYS = frozenset({
    "signup_policy", "default_member_role", "entra_profile_sync", "google_profile_sync", "smtp",
    # Settings → Sandbox: written only by the sandbox routes (manage_sandboxes).
    "agent_sandboxes",
    # Settings → Branding: written only by org_theme_service, which validates
    # colours and text and owns the background picture.
    "theme",
    # Which outside domains the agent may notify: validated and audited by its
    # own endpoint (notify_recipient_policy).
    "notify_recipients",
})

# Config keys GET /organization/settings withholds from callers without
# manage_settings: who may join and with which role, security and data
# protection policy, usage limits. Each has an admin page (or a dedicated,
# permission-checked endpoint) and nothing else reads it. Feature switches stay
# readable: the app needs them to know what to show. Mark a new admin-only key
# here.
ADMIN_ONLY_CONFIG_KEYS = frozenset({
    # Joining and identity
    "signup_policy", "default_member_role", "entra_profile_sync", "google_profile_sync",
    # Security (members read their own API-key limit from /api_keys/policy)
    "session_lifetime_hours", "whatsapp_reverify_days", "email_reverify_days", "slack_reverify_days",
    "teams_reverify_days", "google_chat_reverify_days", "api_key_max_lifetime_days", "mcp_token_lifetime_days",
    "allow_admin_private_content", "enforce_private_connectors", "landlock",
    # Data protection and retention
    "pii_protection", "step_retention_days", "file_retention_days", "report_retention_days",
    "artifact_retention_days",
    # Channels
    "teams_session_max_age_hours", "whatsapp_session_max_age_hours", "google_chat_session_max_age_hours",
    "slack_announce_new_report", "teams_announce_new_report", "google_chat_announce_new_report",
    "email_announce_new_report", "whatsapp_voice_model_id",
    # Agents
    "agent_automation_defaults", "agent_sandboxes", "harness_locked_settings",
    # What generated code may do, and how much
    "sandbox_web_fetch_max_urls", "sandbox_browser_allow_mutating_requests", "sandbox_browser_max_pages",
    "sandbox_lists_max_rows", "sandbox_llm_max_values", "sandbox_llm_max_values_background", "sandbox_llm_cache_days",
    # Broadcast, webhook and prompt limits
    "broadcast_max_recipients", "broadcast_max_per_day", "broadcast_second_approver_above",
    "broadcast_whatsapp_wait_days", "broadcast_allow_external", "broadcast_external_domains",
    "broadcast_allow_auto_send", "broadcast_model", "broadcast_monthly_budget_usd", "broadcast_max_attachment_mb",
    "broadcast_send_window", "broadcast_retention_days", "broadcast_require_source_access",
    "max_webhooks", "webhook_rate_limit_per_min", "webhook_rate_limit_per_hour",
    "prompt_rate_limit_per_minute", "prompt_rate_limit_per_hour", "prompt_rate_limit_per_day",
})


class OrganizationSettingsService:
    def __init__(self):
        pass

    async def get_settings(
        self, 
        db: AsyncSession, 
        organization: Organization,
        current_user: User
    ):
        """Get settings for an organization"""
        result = await db.execute(
            select(OrganizationSettings)
            .filter(OrganizationSettings.organization_id == organization.id)
        )
        
        settings = result.scalar_one_or_none()
        
        # If settings don't exist yet, create default ones
        if not settings:
            settings = await self.create_default_settings(db, organization, current_user)
        else:
            # Check for any new features in schema that aren't in the DB
            await self._sync_new_features(db, settings)
            
        return settings

    async def get_settings_for_caller(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> OrganizationSettingsSchema:
        """The settings as this caller may read them: whole with
        manage_settings, otherwise without the values of
        ADMIN_ONLY_CONFIG_KEYS. The response keeps every field; a withheld one
        is filled from the schema's default."""
        from app.core.permission_resolver import resolve_permissions

        settings = await self.get_settings(db, organization, current_user)
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        if resolved.has_org_permission("manage_settings"):
            return OrganizationSettingsSchema.model_validate(settings)

        stored = settings.config or {}
        config = {key: value for key, value in stored.items() if key not in ADMIN_ONLY_CONFIG_KEYS}
        if resolved.has_org_permission("manage_llm") or resolved.has_any_resource_permission("manage_llm", "llm_provider"):
            # The LLM page names the PII policy each provider gets. The rules
            # themselves stay with the PII page.
            pii = stored.get("pii_protection") or {}
            config["pii_protection"] = {
                "enabled": bool(pii.get("enabled")),
                "provider_policies": pii.get("provider_policies") or {},
                "policies": {policy_id: {"name": policy.get("name") or policy_id}
                             for policy_id, policy in (pii.get("policies") or {}).items()},
            }
        return OrganizationSettingsSchema(
            id=str(settings.id), organization_id=str(settings.organization_id), config=config,
            created_at=settings.created_at, updated_at=settings.updated_at,
        )

    @staticmethod
    def _is_feature_dict(d) -> bool:
        """Matches OrganizationSettings.get_config's FeatureConfig heuristic."""
        return isinstance(d, dict) and all(k in d for k in ('name', 'description'))

    @classmethod
    def _refresh_feature_metadata(cls, stored, schema_feature) -> bool:
        """Overwrite code-owned metadata (name/description/editable/is_lab) on a
        stored feature entry with the schema's current values. ``value`` and
        ``state`` belong to the org and are left untouched. Returns True if
        anything changed."""
        if not (cls._is_feature_dict(stored) and cls._is_feature_dict(schema_feature)):
            return False
        changed = False
        for meta_key in ('name', 'description', 'editable', 'is_lab'):
            if meta_key in schema_feature and stored.get(meta_key) != schema_feature[meta_key]:
                stored[meta_key] = schema_feature[meta_key]
                changed = True
        return changed

    @classmethod
    def _repair_partial_feature(cls, config: dict, key: str, schema_feature) -> bool:
        """A feature entry stored without its metadata (e.g. {'value': False},
        written by a build that did not know the key yet) fails the response
        model and makes every settings read and write 500. Rebuild it from the
        schema default, keeping the org's own value/state."""
        stored = config.get(key)
        if not (isinstance(stored, dict) and not cls._is_feature_dict(stored)
                and cls._is_feature_dict(schema_feature)):
            return False
        merged = {**schema_feature, **{k: v for k, v in stored.items() if k in ('value', 'state')}}
        if 'value' in stored and 'state' not in stored:
            merged.pop('state', None)  # let FeatureConfig derive state from the stored value
        config[key] = FeatureConfig(**merged).dict()
        return True

    async def _sync_new_features(self, db: AsyncSession, settings: OrganizationSettings):
        """Sync the stored config with the schema: add new features, refresh
        code-owned metadata on existing ones (so renames/description edits and
        editable/is_lab flips reach orgs created before the change), and drop
        feature entries whose schema field was removed."""
        schema_config = OrganizationSettingsConfig()
        # Ensure current_config is mutable and handles potential None
        current_config = dict(settings.config) if settings.config else {}
        config_modified = False

        # Ensure top-level keys from schema exist
        schema_dict = schema_config.dict(exclude={'ai_features'})
        for key, feature_or_value in schema_dict.items():
             if key not in current_config:
                 # Store the dict representation if it's a FeatureConfig
                 current_config[key] = feature_or_value if not isinstance(feature_or_value, FeatureConfig) else feature_or_value.dict()
                 config_modified = True
             elif self._refresh_feature_metadata(current_config[key], feature_or_value):
                 config_modified = True
             elif self._repair_partial_feature(current_config, key, feature_or_value):
                 config_modified = True

        # "No default decision model" used to be stored as None, which
        # FeatureConfig turns into True. It is an empty model id.
        stored = current_config.get('default_decision_model_id')
        if self._is_feature_dict(stored) and not isinstance(stored.get('value'), str):
            current_config['default_decision_model_id'] = {**stored, 'value': ''}
            config_modified = True

        # Drop stored feature entries (never plain values or nested blocks like
        # signup_policy/onboarding) whose schema field no longer exists, so
        # removed settings stop rendering for orgs that snapshotted them.
        for key in list(current_config.keys()):
            if key not in schema_dict and key != 'ai_features' and self._is_feature_dict(current_config[key]):
                del current_config[key]
                config_modified = True

        # Ensure 'ai_features' key exists and sync individual AI features
        if 'ai_features' not in current_config:
            current_config['ai_features'] = {}
            config_modified = True # Mark modified if ai_features dict itself was added

        schema_ai_features = schema_config.ai_features
        # Ensure current_config['ai_features'] is a dict
        if not isinstance(current_config.get('ai_features'), dict):
            current_config['ai_features'] = {}
            config_modified = True

        for key, feature in schema_ai_features.items():
            if key not in current_config['ai_features']:
                current_config['ai_features'][key] = feature.dict()
                config_modified = True
            elif self._refresh_feature_metadata(current_config['ai_features'][key], feature.dict()):
                config_modified = True

        # Only update DB if new features were added
        if config_modified:
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)

    async def update_settings(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        settings_data: OrganizationSettingsUpdate
    ):
        """Update organization settings"""
        settings = await self.get_settings(db, organization, current_user)
        # Ensure settings.config is a dictionary
        if settings.config is None:
             settings.config = {}
             flag_modified(settings, "config") # Mark as modified if initialized

        update_data = settings_data.dict(exclude_unset=True)

        # Keys owned by dedicated endpoints with stricter gates / validation
        # (signup policy and the default member role need full_admin_access, profile sync needs
        # manage_identity_providers, SMTP encrypts its password). The generic
        # writer only needs manage_settings, so it must never write them.
        protected = sorted(set((update_data.get('config') or {})) & PROTECTED_CONFIG_KEYS)
        if protected:
            raise HTTPException(
                status_code=403,
                detail=f"These settings must be changed through their dedicated endpoints: {', '.join(protected)}",
            )

        # Who may read private monitoring content is a full-admin decision:
        # manage_settings alone must not widen it.
        from app.services import private_content
        private_content_before = None
        enforce_before = None
        _private_keys = {private_content.SETTING_KEY, private_content.ENFORCE_KEY}
        _sent = set((update_data.get('config') or {})) | set(((update_data.get('config') or {}).get('ai_features') or {}))
        if _private_keys & _sent:
            if not await private_content.is_full_admin(db, current_user, organization):
                raise HTTPException(
                    status_code=403,
                    detail="Only a full admin can change who may view private content",
                )
            private_content_before = await private_content.admins_may_reveal(db, organization.id)
            enforce_before = await private_content.connectors_enforced(db, organization.id)

        if 'config' in update_data and update_data['config']:
            # Use dict() to ensure we have a mutable copy
            current_config = dict(settings.config)
            config_changed = False
            changed_ai_features: list = []

            # Handle AI features updates
            if 'ai_features' in update_data['config']:
                ai_features_updates = update_data['config']['ai_features']

                if 'ai_features' not in current_config:
                    current_config['ai_features'] = {}

                for feature_name, feature_data in ai_features_updates.items():
                    # Get current feature config from DB or default from schema
                    current_feature_dict = current_config['ai_features'].get(feature_name)
                    if not current_feature_dict:
                         # Feature not in DB, get default from schema
                         default_feature = OrganizationSettingsConfig().ai_features.get(feature_name)
                         if not default_feature: continue # Skip if feature unknown
                         current_feature_dict = default_feature.dict()
                         current_config['ai_features'][feature_name] = current_feature_dict # Add to config

                    # Create FeatureConfig object from current data to check properties
                    feature = FeatureConfig(**current_feature_dict)

                    if not feature.editable or feature.state == FeatureState.LOCKED:
                         # Allow updating non-editable/locked features only if the update doesn't change 'value' or 'state'
                         can_update = True
                         if 'value' in feature_data and feature_data['value'] != feature.value:
                             can_update = False
                         if 'state' in feature_data and feature_data['state'] != feature.state:
                             can_update = False

                         if not can_update:
                              raise HTTPException(
                                  status_code=403,
                                  detail=f"Feature '{feature_name}' cannot be modified"
                              )

                    # Apply updates from feature_data to the dictionary
                    original_dict = current_feature_dict.copy()
                    for field, value in feature_data.items():
                         if hasattr(feature, field): # Check if field is valid for FeatureConfig
                             current_feature_dict[field] = value

                    # Re-validate and potentially adjust state/value based on changes
                    updated_feature = FeatureConfig(**current_feature_dict)
                    current_config['ai_features'][feature_name] = updated_feature.dict()

                    if current_config['ai_features'][feature_name] != original_dict:
                        config_changed = True
                        changed_ai_features.append((feature_name, current_feature_dict.get('value')))


            # Handle top-level feature updates
            pii_changed = False
            # Audit entries for PII policy / provider assignment changes.
            pii_audit_entries: list = []
            for key, value_update in update_data['config'].items():
                if key != 'ai_features':
                    # Workspace settings (Settings → General). Merged over the
                    # stored object so a page that saves one field at a time
                    # never resets the others, and validated so an empty AI
                    # analyst name is a 400 instead of being stored. The icon
                    # fields belong to the icon endpoints, which validate and
                    # store the file; this writer keeps whatever they stored.
                    if key == 'general':
                        if not isinstance(value_update, dict):
                            raise HTTPException(status_code=400, detail="Invalid general settings payload.")
                        stored = dict(current_config.get('general') or {})
                        incoming = {k: v for k, v in value_update.items() if k not in ('icon_key', 'icon_url')}
                        try:
                            validated = OrganizationSettingsConfig.GeneralConfig(**{**stored, **incoming})
                        except Exception as e:
                            raise HTTPException(status_code=400, detail=f"Invalid general settings: {e}")
                        merged = {**stored, **validated.dict()}
                        if current_config.get('general') != merged:
                            current_config['general'] = merged
                            config_changed = True
                        continue
                    # PII protection (enterprise). Validated + normalized via the
                    # schema; custom rule regexes are compiled so a bad pattern is
                    # rejected at save time rather than silently skipped at runtime.
                    if key == 'pii_protection':
                        if not has_feature("pii_protection"):
                            raise HTTPException(
                                status_code=402,
                                detail="PII protection requires an enterprise license."
                            )
                        if not isinstance(value_update, dict):
                            raise HTTPException(status_code=400, detail="Invalid PII protection payload.")
                        from app.schemas.organization_settings_schema import PiiProtectionConfig
                        from app.ai.llm.pii.redactor import validate_pattern
                        from app.ai.llm.pii import policy as pii_policy
                        existing = current_config.get('pii_protection') or {}
                        try:
                            pii_policy.validate_update(value_update, existing)
                            merged = pii_policy.apply_update(existing, value_update)
                            merged["provider_policies"] = await self._resolve_pii_provider_policies(
                                db, organization, merged["provider_policies"],
                                pii_policy.normalize(existing)["provider_policies"],
                            )
                            merged["agent_policies"] = await self._resolve_pii_agent_policies(
                                db, organization, merged.get("agent_policies") or {},
                                pii_policy.normalize(existing)["agent_policies"],
                            )
                            validated = PiiProtectionConfig(**merged)
                            self._require_pii_detector_for(merged, pii_policy.normalize(existing))
                        except HTTPException:
                            raise
                        except Exception as e:
                            raise HTTPException(status_code=400, detail=f"Invalid PII protection config: {e}")
                        for rule in validated.custom_rules:
                            if not rule.patterns and not rule.terms:
                                raise HTTPException(
                                    status_code=400,
                                    detail=f"Rule '{rule.name}' must have at least one pattern or term."
                                )
                            for pat in rule.patterns:
                                err = validate_pattern(pat)
                                if err:
                                    raise HTTPException(
                                        status_code=400,
                                        detail=f"Rule '{rule.name}': {err}"
                                    )
                        normalized = validated.model_dump()
                        pii_audit_entries = pii_policy.diff_for_audit(
                            pii_policy.normalize(existing), pii_policy.normalize(normalized)
                        )
                        if current_config.get('pii_protection') != normalized:
                            current_config['pii_protection'] = normalized
                            config_changed = True
                            pii_changed = True
                        continue
                    # Enterprise check for step_retention_days
                    if key == 'step_retention_days':
                        if not has_feature("step_retention_config"):
                            raise HTTPException(
                                status_code=402,
                                detail="Configuring step retention requires an enterprise license."
                            )
                        # Validate range (7-365 days)
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if not isinstance(new_value, int) or new_value < 7 or new_value > 365:
                            raise HTTPException(
                                status_code=400,
                                detail="Step retention days must be between 7 and 365."
                            )
                    # Retention (days): empty or 0 keeps everything, 1..3650
                    # deletes for good. Refused, not coerced, when invalid.
                    if key in RETENTION_KEYS and not (isinstance(value_update, dict) and 'value' not in value_update):
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        try:
                            value_update = {'value': normalize_retention(new_value)}
                        except ValueError as e:
                            raise HTTPException(status_code=400, detail=str(e))
                        # Report and dashboard retention are enterprise; turning
                        # either off (0) is always allowed.
                        if (key in ENTERPRISE_RETENTION_KEYS and value_update['value']
                                and not has_feature(RETENTION_LICENSE_FEATURE)):
                            raise HTTPException(
                                status_code=402,
                                detail="Report and dashboard retention require an enterprise license."
                            )
                    # Rate limits (prompts per user, webhook deliveries per
                    # org): a whole number >= 0; empty or 0 = no limit.
                    # Refused, not coerced, when invalid.
                    if key in RATE_LIMIT_SETTING_KEYS and not (isinstance(value_update, dict) and 'value' not in value_update):
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        try:
                            value_update = {'value': normalize_rate_limit(new_value)}
                        except ValueError as e:
                            raise HTTPException(status_code=400, detail=str(e))
                    # Enterprise check for the Auto model router. Enabling it
                    # requires the license; turning it OFF is always allowed so a
                    # lapsed license can't strand an org with routing stuck on.
                    if key == 'model_training':
                        flag = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if flag is not False and not has_feature("model_training"):
                            raise HTTPException(402, "Model training requires the enterprise model training feature")
                    if key == 'model_routing':
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if new_value and not has_feature("model_routing"):
                            raise HTTPException(
                                status_code=402,
                                detail="The Auto model router requires an enterprise license."
                            )
                    # Auto router method: small_model | decision (+ the decision
                    # model and its confidence threshold). Merged over the stored
                    # value so a partial update keeps the other fields.
                    if key == 'model_routing_decision':
                        from app.ai.model_router import validate_routing_decision_update
                        incoming = value_update.get('value') if isinstance(value_update, dict) else value_update
                        stored = current_config.get(key)
                        stored_value = stored.get('value') if isinstance(stored, dict) else None
                        normalized = await validate_routing_decision_update(db, organization, stored_value, incoming)
                        value_update = {'value': normalized}
                    # Default decision model: empty, or an enabled decision model
                    # of this organization.
                    if key == 'default_decision_model_id':
                        from app.ai.model_router import _load_decision_model
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if new_value in (None, ''):
                            value_update = {'value': ''}  # None would be read as a switch that is on
                        elif not isinstance(new_value, str) or await _load_decision_model(db, organization, new_value) is None:
                            raise HTTPException(status_code=400,
                                                detail="Choose an enabled decision model of this organization.")
                        else:
                            value_update = {'value': new_value}
                    # The judge's models: empty (automatic), or a model that can do that job.
                    if key in ('judge_first_model_id', 'judge_second_model_id'):
                        from app.services.run_judge_service import load_judge_model
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        chat_only = key == 'judge_second_model_id'
                        if new_value not in (None, '') and await load_judge_model(
                                db, str(organization.id), new_value, chat_only=chat_only) is None:
                            raise HTTPException(status_code=400, detail=(
                                "Choose an enabled chat model of this organization." if chat_only
                                else "Choose an enabled chat or decision model of this organization."))
                        value_update = {'value': new_value or ''}
                    # Whole-number settings within their bounds (LLM functions in code, WhatsApp wait, judge).
                    if key in ('sandbox_llm_max_values', 'sandbox_llm_max_values_background', 'sandbox_llm_cache_days',
                               'broadcast_whatsapp_wait_days', 'judge_recheck_percent'):
                        bounds = {'sandbox_llm_max_values': (1, 50_000),
                                  'sandbox_llm_max_values_background': (1, 2_000_000),
                                  'sandbox_llm_cache_days': (0, 3650),
                                  'broadcast_whatsapp_wait_days': (1, 30),
                                  'judge_recheck_percent': (0, 100)}[key]
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if isinstance(new_value, bool) or not isinstance(new_value, int) \
                                or not (bounds[0] <= new_value <= bounds[1]):
                            raise HTTPException(status_code=400,
                                                detail=f"{key} must be a whole number from {bounds[0]} to {bounds[1]}.")
                        value_update = {'value': new_value}
                    # Landlock: default | yes | no. "no" is refused while
                    # the operator requires it (explicit BOW_SANDBOX_REQUIRE_LANDLOCK=1).
                    if key == 'landlock':
                        from app.ai.code_execution.sandbox.config import LANDLOCK_CHOICES, host_locks_landlock
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        choice = new_value.strip().lower() if isinstance(new_value, str) else None
                        if choice not in LANDLOCK_CHOICES:
                            raise HTTPException(status_code=400,
                                                detail="landlock must be default, yes or no.")
                        if choice == "no" and host_locks_landlock():
                            raise HTTPException(status_code=400,
                                                detail="This server requires Landlock "
                                                       "(BOW_SANDBOX_REQUIRE_LANDLOCK=1).")
                        value_update = {'value': choice}
                    # Context profile and per-tool overrides (app/ai/context_profiles.py).
                    if key in ('context_profile', 'context_tool_overrides'):
                        from app.services.context_profile_service import validate_settings_update as _validate_cp
                        incoming = value_update.get('value') if isinstance(value_update, dict) else value_update
                        stored = current_config.get(key)
                        stored_value = stored.get('value') if isinstance(stored, dict) else None
                        value_update = {'value': _validate_cp(key, stored_value, incoming)}
                    # Tool permission mode: normalized and merged over the stored
                    # value; a judge decision model must be an enabled decision model.
                    if key == 'tool_permission_mode':
                        from app.services.tool_permission_mode import validate_settings_update
                        incoming = value_update.get('value') if isinstance(value_update, dict) else value_update
                        stored = current_config.get(key)
                        stored_value = stored.get('value') if isinstance(stored, dict) else None
                        value_update = {'value': await validate_settings_update(db, organization, stored_value, incoming)}
                    # Enterprise check for LLM fallback. Same shape as the Auto
                    # router: enabling needs the license, disabling is always
                    # allowed so a lapsed license can't strand it on.
                    if key == 'llm_fallback':
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if new_value and not has_feature("llm_fallback"):
                            raise HTTPException(
                                status_code=402,
                                detail="LLM fallback requires an enterprise license."
                            )
                    # The fallback order itself is managed via POST /llm/fallback_order
                    # (validated against real models there); if it arrives through the
                    # generic settings path, still enforce shape + license.
                    if key == 'llm_fallback_order':
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if not isinstance(new_value, list) or not all(isinstance(x, str) for x in new_value):
                            raise HTTPException(
                                status_code=400,
                                detail="llm_fallback_order must be a list of model ids."
                            )
                        if new_value and not has_feature("llm_fallback"):
                            raise HTTPException(
                                status_code=402,
                                detail="LLM fallback requires an enterprise license."
                            )
                        # Normalize so a {'value': [...]} payload is stored as the bare list.
                        value_update = new_value
                    # Voice messages on WhatsApp: automatic (empty), "off", or an
                    # enabled transcription model of this organization.
                    if key == 'whatsapp_voice_model_id':
                        from app.services.voice_transcription import VOICE_OFF, enabled_transcription_models
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if new_value in (None, ''):
                            value_update = None
                        elif new_value == VOICE_OFF:
                            value_update = VOICE_OFF
                        elif not isinstance(new_value, str) or new_value not in {
                            str(m.id) for m in await enabled_transcription_models(db, str(organization.id))
                        }:
                            raise HTTPException(status_code=400,
                                                detail="Choose an enabled transcription model of this organization.")
                        else:
                            value_update = new_value
                    # Range check for the Teams/WhatsApp/Google Chat conversation
                    # reuse windows (plain-int settings, edited from the Channels page).
                    if key in ('teams_session_max_age_hours', 'whatsapp_session_max_age_hours', 'google_chat_session_max_age_hours'):
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if not isinstance(new_value, int) or isinstance(new_value, bool) or new_value < 1 or new_value > 720:
                            raise HTTPException(
                                status_code=400,
                                detail="Session staleness must be between 1 and 720 hours."
                            )
                        # Normalize so a {'value': N} payload is stored as the bare int.
                        value_update = new_value
                    # Sign-in lifetimes (Admin > Security): plain ints, refused
                    # rather than clamped (app/services/access_lifetime.py).
                    if key in access_lifetime.BOUNDS:
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        try:
                            value_update = access_lifetime.validate(key, new_value)
                        except ValueError as e:
                            raise HTTPException(status_code=400, detail=str(e))
                    # Custom-table limits: whole numbers inside the ranges in
                    # fast/limits.py. Refused rather than clamped so the admin
                    # sees that the value they typed is not the one in force.
                    if key in fast_limits.SETTINGS:
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if not (isinstance(value_update, dict) and 'value' not in value_update):
                            try:
                                fast_limits.validate_setting(key, new_value)
                            except ValueError as e:
                                raise HTTPException(status_code=400, detail=str(e))
                    # Agent per-cell character cap: a whole number in range.
                    # Refused rather than clamped, like the limits above.
                    if key == PREVIEW_CELL_CHARS_SETTING and not (isinstance(value_update, dict) and 'value' not in value_update):
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if (not isinstance(new_value, int) or isinstance(new_value, bool)
                                or not PREVIEW_CELL_CHARS_MIN <= new_value <= PREVIEW_CELL_CHARS_MAX):
                            raise HTTPException(
                                status_code=400,
                                detail=f"Max characters per cell must be a whole number between {PREVIEW_CELL_CHARS_MIN} and {PREVIEW_CELL_CHARS_MAX}."
                            )
                    # Bool check for the per-platform "announce new conversation
                    # report" toggles (plain-bool settings, edited from the
                    # Channels page integration modals).
                    if key in ('slack_announce_new_report', 'teams_announce_new_report', 'google_chat_announce_new_report', 'email_announce_new_report'):
                        new_value = value_update.get('value') if isinstance(value_update, dict) else value_update
                        if not isinstance(new_value, bool):
                            raise HTTPException(
                                status_code=400,
                                detail="Announce new report must be a boolean."
                            )
                        # Normalize so a {'value': b} payload is stored as the bare bool.
                        value_update = new_value
                    # Get current config dict from DB or default from schema
                    current_value_dict = current_config.get(key)
                    is_feature = False
                    default_config = getattr(OrganizationSettingsConfig(), key, None)

                    if isinstance(default_config, FeatureConfig):
                         is_feature = True
                         if not current_value_dict:
                             # Feature not in DB, get default from schema
                             current_value_dict = default_config.dict()
                             current_config[key] = current_value_dict # Add to config


                    if is_feature and isinstance(current_value_dict, dict):
                         feature = FeatureConfig(**current_value_dict)

                         if not feature.editable or feature.state == FeatureState.LOCKED:
                            can_update = True
                            if isinstance(value_update, dict):
                                if 'value' in value_update and value_update['value'] != feature.value:
                                    can_update = False
                                if 'state' in value_update and value_update['state'] != feature.state:
                                    can_update = False
                            # Allow updating if it's not a dict (e.g. direct value update) only if value doesn't change
                            elif value_update != feature.value:
                                 can_update = False


                            if not can_update:
                                raise HTTPException(
                                     status_code=403,
                                     detail=f"Feature '{key}' cannot be modified"
                                )

                         original_dict = current_value_dict.copy()
                         if isinstance(value_update, dict):
                             for field, field_value in value_update.items():
                                 if hasattr(feature, field):
                                     current_value_dict[field] = field_value
                         else:
                             # Assume direct update is for the 'value' field
                             current_value_dict['value'] = value_update

                         # Re-validate and potentially adjust state/value
                         updated_feature = FeatureConfig(**current_value_dict)
                         current_config[key] = updated_feature.dict()

                         if current_config[key] != original_dict:
                             config_changed = True
                    elif key in current_config and current_config[key] != value_update : # Handle non-feature config update or addition
                         current_config[key] = value_update
                         config_changed = True
                    elif key not in current_config: # Handle adding new non-feature key
                         current_config[key] = value_update
                         config_changed = True


            if config_changed:
                settings.config = current_config
                settings.updated_at = datetime.utcnow()
                flag_modified(settings, "config")

                db.add(settings) # Add settings to session if changed
                if enforce_before is False and await private_content.connectors_enforced(db, organization.id):
                    # Enforcement goes on: the runs that already used a personal
                    # connector become private in the same transaction, so the
                    # setting is never saved without them.
                    try:
                        await db.flush()
                        await private_content.backfill_private_runs(db, organization.id, commit=False)
                    except Exception:
                        logger.exception("stamping past runs for enforced private connectors failed; nothing saved")
                        await db.rollback()
                        raise HTTPException(
                            status_code=503,
                            detail="Earlier conversations could not be made private, so the setting was not saved. Try again.",
                        )
                await db.commit()
                await db.refresh(settings)

                # Agent check-ins turned off: remove every pending checkin:* job
                # for the org right away and mark those rows cancelled:disabled,
                # so no dormant job is left behind.
                if 'enable_agent_checkins' in update_data['config']:
                    try:
                        from app.services.checkin_policy import feature_enabled
                        if not feature_enabled(settings):
                            from app.services.checkin_service import checkin_service
                            await checkin_service.cancel_all_for_org(db, str(organization.id))
                    except Exception:
                        logger.warning("Failed to cancel pending check-ins on settings-off", exc_info=True)

                # Overnight learning turned off: cancel queued dream runs for
                # the org right away (running ones re-check the setting before
                # every write and stop there).
                if any(k in update_data['config'] for k in ('enable_agent_dreaming', 'enable_user_memory')):
                    try:
                        from app.services.dreams import common as dream_common
                        from app.services.dreams.runtime import dream_runtime
                        from app.models.dream_run import KIND_AGENT, KIND_USER
                        if not dream_common.agent_dreaming_enabled(settings):
                            await dream_runtime.cancel_queued_for_org(db, str(organization.id), KIND_AGENT)
                        if not dream_common.user_dreaming_enabled(settings):
                            await dream_runtime.cancel_queued_for_org(db, str(organization.id), KIND_USER)
                    except Exception:
                        logger.warning("Failed to cancel queued dream runs on settings-off", exc_info=True)

                # Drop the cached PII redactor so a toggle/rule change takes
                # effect immediately instead of waiting out the loader TTL.
                if pii_changed:
                    try:
                        from app.ai.llm.pii.loader import invalidate as invalidate_pii_cache
                        invalidate_pii_cache(str(organization.id))
                    except Exception:
                        pass

                # Telemetry: never the PII rule patterns/regexes themselves —
                # just whether protection is on and how many rules exist.
                try:
                    for _feature_name, _feature_value in changed_ai_features:
                        await telemetry.capture(
                            "ai_feature_updated",
                            {"feature_name": _feature_name, "new_value": _feature_value},
                            user_id=current_user.id,
                            org_id=organization.id,
                        )
                    if pii_changed:
                        _pii_cfg = current_config.get('pii_protection') or {}
                        await telemetry.capture(
                            "pii_protection_updated",
                            {
                                "enabled": _pii_cfg.get("enabled"),
                                "rule_count": len(_pii_cfg.get("custom_rules") or []),
                            },
                            user_id=current_user.id,
                            org_id=organization.id,
                        )
                except Exception:
                    pass

                # Audit log
                try:
                    await audit_service.log(
                        db=db,
                        organization_id=str(organization.id),
                        action="settings.updated",
                        user_id=str(current_user.id),
                        resource_type="organization_settings",
                        resource_id=str(settings.id),
                        details={"changed_keys": list(update_data.get('config', {}).keys())},
                    )
                except Exception:
                    pass
                if private_content_before is not None:
                    try:
                        private_content_after = await private_content.admins_may_reveal(db, organization.id)
                        if private_content_after != private_content_before:
                            await audit_service.log(
                                db=db,
                                organization_id=str(organization.id),
                                action=private_content.AUDIT_SETTING_CHANGED,
                                user_id=str(current_user.id),
                                resource_type="organization_settings",
                                resource_id=str(settings.id),
                                details={"from": private_content_before, "to": private_content_after},
                            )
                    except Exception:
                        pass
                if enforce_before is not None:
                    try:
                        enforce_after = await private_content.connectors_enforced(db, organization.id)
                        if enforce_after != enforce_before:
                            await audit_service.log(
                                db=db,
                                organization_id=str(organization.id),
                                action=private_content.AUDIT_ENFORCE_CHANGED,
                                user_id=str(current_user.id),
                                resource_type="organization_settings",
                                resource_id=str(settings.id),
                                details={"from": enforce_before, "to": enforce_after},
                            )
                    except Exception:
                        logger.exception("applying the private-connectors setting to past runs failed")
                # Policies decide what each provider receives, so each change
                # gets its own audit entry (ids, names and changed settings only).
                for _entry in pii_audit_entries:
                    try:
                        await audit_service.log(
                            db=db,
                            organization_id=str(organization.id),
                            action=_entry["action"],
                            user_id=str(current_user.id),
                            resource_type="organization_settings",
                            resource_id=str(settings.id),
                            details=_entry["details"],
                        )
                    except Exception:
                        pass

        return settings

    @staticmethod
    def _require_pii_detector_for(merged: dict, previous: dict) -> None:
        """Turning a detector rule (names, locations…) on needs a detector on
        this instance. Without one the rule could only ever refuse every
        request (or silently do nothing), so the save says so instead. A rule
        that was already on is left alone: an instance whose detector went away
        must still be able to save other settings."""
        newly_on = []
        for pid, pol in (merged.get("policies") or {}).items():
            before = ((previous.get("policies") or {}).get(pid) or {}).get("detector_overrides") or {}
            for entity, opts in (pol.get("detector_overrides") or {}).items():
                if opts.get("enabled") and not (before.get(entity) or {}).get("enabled"):
                    newly_on.append(entity)
        if not newly_on:
            return
        from app.ai.llm.pii.detectors import detector_status
        if not detector_status()["available"]:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Invalid PII protection config: detecting names, locations or organizations needs a "
                    "PII detector. Install the backend's 'pii' extra or set pii.presidio_url."
                ),
            )

    async def _resolve_pii_agent_policies(
        self,
        db: AsyncSession,
        organization: Organization,
        requested: dict,
        previously_stored: dict,
    ) -> dict:
        """Keep only assignments for this org's live agents (data sources),
        with the same rules as provider assignments: a new unknown id is a
        400, a stored one whose agent was deleted is dropped quietly."""
        if not requested:
            return {}
        from app.models.data_source import DataSource

        result = await db.execute(
            select(DataSource.id).filter(
                DataSource.organization_id == organization.id,
                DataSource.id.in_(list(requested.keys())),
                DataSource.deleted_at == None,  # noqa: E711
            )
        )
        live = {str(i) for i in result.scalars().all()}
        stored = set((previously_stored or {}).keys())
        if any(aid not in live and aid not in stored for aid in requested):
            raise HTTPException(
                status_code=400,
                detail="Invalid PII protection config: unknown agent in the policy assignments.",
            )
        return {aid: pol for aid, pol in requested.items() if aid in live}

    async def _resolve_pii_provider_policies(
        self,
        db: AsyncSession,
        organization: Organization,
        requested: dict,
        previously_stored: dict,
    ) -> dict:
        """Keep only assignments for this org's live LLM providers.

        A newly assigned provider id that is not one of them is rejected (a typo
        or another org's provider). A stored assignment whose provider has since
        been deleted is dropped quietly, so it never blocks unrelated saves.
        """
        if not requested:
            return {}
        from app.models.llm_provider import LLMProvider

        result = await db.execute(
            select(LLMProvider.id).filter(
                LLMProvider.organization_id == organization.id,
                LLMProvider.id.in_(list(requested.keys())),
                LLMProvider.deleted_at == None,  # noqa: E711
            )
        )
        live = {str(pid) for pid in result.scalars().all()}
        stored = set((previously_stored or {}).keys())
        unknown = [pid for pid in requested if pid not in live and pid not in stored]
        if unknown:
            raise HTTPException(
                status_code=400,
                detail="Invalid PII protection config: unknown LLM provider in the policy assignments.",
            )
        return {pid: pol for pid, pol in requested.items() if pid in live}

    async def set_general_icon(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        file: UploadFile
    ):
        """Validate, process (resize preserving aspect ratio), store icon on disk and update settings.general.icon fields."""
        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None:
            settings.config = {}

        content_type = (file.content_type or "").lower()
        if content_type not in ("image/png", "image/jpeg", "image/jpg"):
            raise HTTPException(status_code=400, detail="Unsupported image type. Use PNG or JPEG")

        raw = await file.read()
        if len(raw) > 512 * 1024:
            raise HTTPException(status_code=400, detail="Icon too large. Max 512KB")

        try:
            image = Image.open(BytesIO(raw))
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid image file")

        # Convert to RGBA for consistent output
        image = image.convert("RGBA")
        width, height = image.size

        # Resize to fit within max bounds while preserving aspect ratio
        max_width, max_height = 512, 256
        scale = min(max_width / width, max_height / height, 1.0)  # Don't upscale
        if scale < 1.0:
            new_width = int(width * scale)
            new_height = int(height * scale)
            image = image.resize((new_width, new_height), Image.Resampling.LANCZOS)

        # storage path
        base_dir = os.path.abspath(os.path.join(os.getcwd(), "uploads", "branding"))
        os.makedirs(base_dir, exist_ok=True)

        digest = hashlib.sha256(raw).hexdigest()[:16]
        filename = f"{organization.id}-{digest}.png"
        file_path = os.path.join(base_dir, filename)

        # save as PNG
        with open(file_path, "wb") as f:
            buf = BytesIO()
            image.save(buf, format="PNG")
            f.write(buf.getvalue())
        from app.services import storage
        await storage.apersist(file_path, "image/png")

        # update settings
        general = dict(settings.config.get("general", {}))
        general["icon_key"] = filename
        general["icon_url"] = f"/api/general/icon/{filename}"
        settings.config["general"] = general

        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="settings.icon_uploaded",
                user_id=str(current_user.id),
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={"filename": filename},
            )
        except Exception:
            pass

        return settings

    async def remove_general_icon(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User
    ):
        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None:
            settings.config = {}

        general = dict(settings.config.get("general", {}))
        icon_key = general.get("icon_key")
        if icon_key:
            base_dir = os.path.abspath(os.path.join(os.getcwd(), "uploads", "branding"))
            file_path = os.path.join(base_dir, icon_key)
            if os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except Exception:
                    pass
            from app.services import storage
            await storage.adiscard(file_path)
        general["icon_key"] = None
        general["icon_url"] = None
        settings.config["general"] = general

        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="settings.icon_removed",
                user_id=str(current_user.id),
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={},
            )
        except Exception:
            pass

        return settings

    async def create_default_settings(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User
    ):
        """Create default settings for a new organization"""
        config = OrganizationSettingsConfig()
        # Use the .dict() method which now correctly handles value/state consistency
        settings = OrganizationSettings(
            organization_id=organization.id,
            config=config.dict()
        )

        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        return settings

    async def get_signup_policy(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> SignupPolicySchema:
        """Return the org's signup policy, defaulting to an empty/disabled one."""
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("signup_policy") or {}
        return SignupPolicySchema(
            enabled=bool(raw.get("enabled", False)),
            allowed_domains=list(raw.get("allowed_domains", []) or []),
            # Empty = no override: domain signups get the org's default member role.
            auto_invite_role=str(raw.get("auto_invite_role") or "").strip(),
        )

    @staticmethod
    def _admitting_domains(policy: dict) -> set:
        """Domains a stored signup policy currently admits (none while disabled)."""
        if not (policy or {}).get("enabled"):
            return set()
        return {str(d).strip().lower() for d in (policy.get("allowed_domains") or []) if isinstance(d, str)}

    async def _assert_may_claim_signup_domains(
        self, db: AsyncSession, organization: Organization, current_user: User,
        *, stored: dict, enabled: bool, domains: list,
    ) -> None:
        """On a deployment with several organizations, which organization an
        email domain joins is an instance-level decision: only an instance
        administrator may make a policy admit a new domain, and a domain
        belongs to at most one organization. Removing domains, disabling the
        policy and changing the role stay with the organization's admins.
        Single-organization deployments are unaffected."""
        from app.errors import AppError, ErrorCode
        from app.settings.config import settings as app_settings

        if not app_settings.bow_config.features.allow_multiple_organizations:
            return
        added = (set(domains) if enabled else set()) - self._admitting_domains(stored)
        if not added:
            return
        if not getattr(current_user, "is_superuser", False):
            raise AppError.forbidden(
                ErrorCode.ORGANIZATION_SIGNUP_DOMAINS_INSTANCE_ADMIN_REQUIRED,
                "Only an instance administrator can assign sign-up domains to an organization.",
            )
        others = await db.execute(
            select(OrganizationSettings)
            .join(Organization, Organization.id == OrganizationSettings.organization_id)
            .where(
                OrganizationSettings.organization_id != organization.id,
                Organization.deleted_at.is_(None),
            )
        )
        for other in others.scalars().all():
            taken = added & self._admitting_domains((other.config or {}).get("signup_policy") or {})
            if taken:
                domain = sorted(taken)[0]
                raise AppError.conflict(
                    ErrorCode.ORGANIZATION_SIGNUP_DOMAIN_CLAIMED,
                    f"The domain {domain} is already assigned to another organization.",
                    domain=domain,
                )

    async def update_signup_policy(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        policy: SignupPolicySchema,
    ) -> SignupPolicySchema:
        """Validate and persist the org's signup policy.

        Validation:
        - domains are normalized (lowercase, trimmed), non-empty, contain a dot,
          no '@' / whitespace / wildcard, deduped
        - auto_invite_role must match an existing system or per-org role
        """
        if not has_feature("domain_signup"):
            raise HTTPException(
                status_code=402,
                detail="Domain-based signup requires an enterprise license.",
            )


        normalized_domains: list[str] = []
        seen: set[str] = set()
        for raw in (policy.allowed_domains or []):
            if not isinstance(raw, str):
                raise HTTPException(status_code=400, detail="Each domain must be a string")
            d = raw.strip().lower()
            if not d:
                continue
            if "@" in d or "*" in d or any(ch.isspace() for ch in d):
                raise HTTPException(status_code=400, detail=f"Invalid domain: {raw!r}")
            if "." not in d or len(d) > 253:
                raise HTTPException(status_code=400, detail=f"Invalid domain: {raw!r}")
            if d in seen:
                continue
            seen.add(d)
            normalized_domains.append(d)

        # Empty = no override: domain signups follow the org's default member
        # role (Members page), so the two settings can't silently disagree.
        role_name = (policy.auto_invite_role or "").strip()
        if role_name:
            # The same resolver provisioning uses, so a save is accepted exactly
            # when the role can be granted (a customized built-in matches both
            # the global row and the org's override; a plain query 500s on that).
            from app.core.permission_resolver import resolve_assignable_role
            if await resolve_assignable_role(db, str(organization.id), role_name) is None:
                raise HTTPException(status_code=400, detail=f"Role '{role_name}' not found")

        if policy.enabled and not normalized_domains:
            raise HTTPException(
                status_code=400,
                detail="At least one allowed domain is required when signup policy is enabled",
            )

        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None:
            settings.config = {}

        await self._assert_may_claim_signup_domains(
            db, organization, current_user,
            stored=(settings.config or {}).get("signup_policy") or {},
            enabled=bool(policy.enabled), domains=normalized_domains,
        )

        current_config = dict(settings.config)
        current_config["signup_policy"] = {
            "enabled": bool(policy.enabled),
            "allowed_domains": normalized_domains,
            "auto_invite_role": role_name,
        }
        settings.config = current_config
        settings.updated_at = datetime.utcnow()
        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="settings.signup_policy_updated",
                user_id=str(current_user.id),
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={
                    "enabled": bool(policy.enabled),
                    "allowed_domains": normalized_domains,
                    "auto_invite_role": role_name,
                },
            )
        except Exception:
            pass

        return SignupPolicySchema(
            enabled=bool(policy.enabled),
            allowed_domains=normalized_domains,
            auto_invite_role=role_name,
        )

    async def get_default_member_role(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> DefaultMemberRoleSchema:
        """Return the org-wide default role for new members (defaults to member)."""
        # The role new members actually get (a deleted or renamed default
        # reads as "member", as provisioning falls back), never a sign-in's
        # embedded host role.
        await self.get_settings(db, organization, current_user)
        role = await stored_default_member_role(db, str(organization.id))
        return DefaultMemberRoleSchema(role=role)

    async def update_default_member_role(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        role: str,
    ) -> DefaultMemberRoleSchema:
        """Validate and persist the org-wide default member role.

        The role must name an existing system role or a role owned by this
        organization (same rule as the signup policy's auto_invite_role). This
        is a core setting — unlike signup_policy it is not gated behind the
        enterprise ``domain_signup`` feature.
        """

        role_name = (role or "").strip() or "member"
        # Same resolver as provisioning (see update_signup_policy).
        from app.core.permission_resolver import resolve_assignable_role
        if await resolve_assignable_role(db, str(organization.id), role_name) is None:
            raise HTTPException(status_code=400, detail=f"Role '{role_name}' not found")

        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        current_config["default_member_role"] = role_name
        settings.config = current_config
        settings.updated_at = datetime.utcnow()
        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                user_id=str(current_user.id),
                action="settings.default_member_role_updated",
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={"default_member_role": role_name},
            )
        except Exception:
            pass

        return DefaultMemberRoleSchema(role=role_name)

    async def get_entra_profile_sync(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> "EntraProfileSyncConfig":
        """Return the org's Entra profile-sync setting (disabled by default)."""
        from app.schemas.organization_settings_schema import (
            EntraProfileSyncConfig,
            ENTRA_PROFILE_SYNC_DEFAULT_FIELDS,
        )
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("entra_profile_sync") or {}
        return EntraProfileSyncConfig(
            enabled=bool(raw.get("enabled", False)),
            fields=list(raw.get("fields") or ENTRA_PROFILE_SYNC_DEFAULT_FIELDS),
        )

    async def update_entra_profile_sync(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        payload: "EntraProfileSyncConfig",
    ) -> "EntraProfileSyncConfig":
        """Validate and persist the org's Entra profile-sync setting.

        Selected fields are filtered to the User.Read-safe allowlist so a
        misconfiguration can't request an admin-consent-only Graph field. When
        the resulting list is empty, fall back to the sensible default subset.
        """
        from app.schemas.organization_settings_schema import (
            EntraProfileSyncConfig,
            ENTRA_PROFILE_SYNC_ALLOWED_FIELDS,
            ENTRA_PROFILE_SYNC_DEFAULT_FIELDS,
        )

        allowed = set(ENTRA_PROFILE_SYNC_ALLOWED_FIELDS)
        # Preserve the admin's ordering; drop anything outside the allowlist.
        seen: set[str] = set()
        fields: list[str] = []
        for f in (payload.fields or []):
            if f in allowed and f not in seen:
                seen.add(f)
                fields.append(f)
        if not fields:
            fields = list(ENTRA_PROFILE_SYNC_DEFAULT_FIELDS)

        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None:
            settings.config = {}

        current_config = dict(settings.config)
        current_config["entra_profile_sync"] = {
            "enabled": bool(payload.enabled),
            "fields": fields,
        }
        settings.config = current_config
        settings.updated_at = datetime.utcnow()
        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="settings.entra_profile_sync_updated",
                user_id=str(current_user.id),
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={"enabled": bool(payload.enabled), "fields": fields},
            )
        except Exception:
            pass

        return EntraProfileSyncConfig(enabled=bool(payload.enabled), fields=fields)

    async def preview_entra_profile(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Fetch sample values from the current admin's own Graph /me profile.

        Powers the settings UI so the admin sees what each attribute would
        actually contain before choosing which to include in AI context. Reads
        every allowlisted field (unset ones come back as null). Best-effort:
        returns ``connected=False`` with a reason when the admin has no Entra
        login on file or Graph rejects the token, rather than erroring.
        """
        from app.schemas.organization_settings_schema import (
            ENTRA_PROFILE_SYNC_ALLOWED_FIELDS,
        )
        from app.ee.oidc.profile_service import (
            EntraReauthRequired,
            fetch_profile_fields,
            get_entra_graph_token,
        )

        result = {
            "connected": False,
            "samples": {},
            "allowed_fields": ENTRA_PROFILE_SYNC_ALLOWED_FIELDS,
            "error": None,
        }

        token = await get_entra_graph_token(db, current_user)
        if not token:
            result["error"] = "no_entra_login"
            return result

        try:
            samples = await fetch_profile_fields(
                db, current_user, ENTRA_PROFILE_SYNC_ALLOWED_FIELDS, access_token=token
            )
        except EntraReauthRequired:
            result["error"] = "reauth_required"
            return result
        except Exception as e:
            result["error"] = f"graph_error: {e}"
            return result

        result["connected"] = True
        result["samples"] = samples
        return result

    async def get_google_profile_sync(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> "GoogleProfileSyncConfig":
        """Return the org's Google profile-sync setting (disabled by default)."""
        from app.schemas.organization_settings_schema import (
            GoogleProfileSyncConfig,
            GOOGLE_PROFILE_SYNC_DEFAULT_FIELDS,
        )
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("google_profile_sync") or {}
        return GoogleProfileSyncConfig(
            enabled=bool(raw.get("enabled", False)),
            fields=list(raw.get("fields") or GOOGLE_PROFILE_SYNC_DEFAULT_FIELDS),
        )

    async def update_google_profile_sync(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        payload: "GoogleProfileSyncConfig",
    ) -> "GoogleProfileSyncConfig":
        """Validate and persist the org's Google profile-sync setting.

        Selected fields are filtered to the allowlist (everything readable with
        the login-granted scopes). When the resulting list is empty, fall back
        to the sensible default subset.
        """
        from app.schemas.organization_settings_schema import (
            GoogleProfileSyncConfig,
            GOOGLE_PROFILE_SYNC_ALLOWED_FIELDS,
            GOOGLE_PROFILE_SYNC_DEFAULT_FIELDS,
        )

        allowed = set(GOOGLE_PROFILE_SYNC_ALLOWED_FIELDS)
        # Preserve the admin's ordering; drop anything outside the allowlist.
        seen: set[str] = set()
        fields: list[str] = []
        for f in (payload.fields or []):
            if f in allowed and f not in seen:
                seen.add(f)
                fields.append(f)
        if not fields:
            fields = list(GOOGLE_PROFILE_SYNC_DEFAULT_FIELDS)

        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None:
            settings.config = {}

        current_config = dict(settings.config)
        current_config["google_profile_sync"] = {
            "enabled": bool(payload.enabled),
            "fields": fields,
        }
        settings.config = current_config
        settings.updated_at = datetime.utcnow()
        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="settings.google_profile_sync_updated",
                user_id=str(current_user.id),
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={"enabled": bool(payload.enabled), "fields": fields},
            )
        except Exception:
            pass

        return GoogleProfileSyncConfig(enabled=bool(payload.enabled), fields=fields)

    async def preview_google_profile(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Fetch sample values from the current admin's own Google profile.

        Powers the settings UI so the admin sees what each attribute would
        actually contain before choosing which to include in AI context.
        Best-effort: returns ``connected=False`` with a reason when the admin
        has no Google login on file or the token has expired, rather than
        erroring.
        """
        from app.schemas.organization_settings_schema import (
            GOOGLE_PROFILE_SYNC_ALLOWED_FIELDS,
        )
        from app.ee.oidc.google_profile_service import (
            GoogleReauthRequired,
            fetch_profile_fields,
            get_google_access_token,
        )

        result = {
            "connected": False,
            "samples": {},
            "allowed_fields": GOOGLE_PROFILE_SYNC_ALLOWED_FIELDS,
            "error": None,
        }

        token = await get_google_access_token(db, current_user)
        if not token:
            result["error"] = "no_google_login"
            return result

        try:
            samples = await fetch_profile_fields(
                db, current_user, GOOGLE_PROFILE_SYNC_ALLOWED_FIELDS, access_token=token
            )
        except GoogleReauthRequired:
            result["error"] = "reauth_required"
            return result
        except Exception as e:
            result["error"] = f"google_error: {e}"
            return result

        result["connected"] = True
        result["samples"] = samples
        return result

    async def get_smtp(self, db: AsyncSession, organization: Organization, current_user: User):
        """Return the org's SMTP server config (password redacted).

        Includes ``active_source`` — the transport system mail is *actually*
        using — resolved through the same code path that sends it, so the page
        cannot claim one thing while the mailer does another.
        """
        from app.schemas.organization_settings_schema import OrgSmtpSchema
        from app.services.email_client_resolver import (
            global_smtp_configured,
            resolve_outbound,
        )

        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("smtp") or {}
        try:
            active_source = (
                await resolve_outbound(db, str(organization.id), purpose="system")
            ).source
        except Exception:  # noqa: BLE001 — a readout must never break the page
            active_source = "none"
        return OrgSmtpSchema(
            enabled=bool(raw.get("enabled", False)),
            host=raw.get("host"),
            port=int(raw.get("port") or 587),
            security=raw.get("security") or "starttls",
            username=raw.get("username"),
            password_set=bool(raw.get("password_enc")),
            from_address=raw.get("from_address"),
            from_name=raw.get("from_name"),
            validate_certs=bool(raw.get("validate_certs", True)),
            active_source=active_source,
            global_configured=global_smtp_configured(),
        )

    async def update_smtp(self, db: AsyncSession, organization: Organization, current_user: User, data):
        """Persist the org's SMTP server; the password is Fernet-encrypted."""
        from app.services.email.secrets import encrypt_secret

        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None:
            settings.config = {}
        current_config = dict(settings.config)
        existing = current_config.get("smtp") or {}

        smtp = {
            "enabled": bool(data.enabled),
            "host": (data.host or "").strip() or None,
            "port": int(data.port or 587),
            "security": data.security or "starttls",
            "username": (data.username or "").strip() or None,
            "from_address": (data.from_address or "").strip() or None,
            "from_name": data.from_name,
            "validate_certs": bool(data.validate_certs),
            # Keep the existing encrypted password unless a new one is supplied.
            "password_enc": existing.get("password_enc"),
        }
        if data.password:
            smtp["password_enc"] = encrypt_secret(data.password)

        if smtp["enabled"]:
            if not smtp["host"]:
                raise HTTPException(status_code=400, detail="SMTP host is required when enabled")
            # Every relay rejects a message with no envelope sender, and
            # build_email refuses to construct one — so an enabled server with
            # no From address is guaranteed to fail at send time. Catch it here
            # instead of at 3am in a scheduled report.
            if not (smtp["from_address"] or smtp["username"]):
                raise HTTPException(
                    status_code=400,
                    detail="A From address is required when a custom SMTP server is enabled",
                )

        current_config["smtp"] = smtp
        settings.config = current_config
        settings.updated_at = datetime.utcnow()
        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id),
                action="settings.org_smtp_updated", user_id=str(current_user.id),
                resource_type="organization_settings", resource_id=str(settings.id),
                details={"enabled": smtp["enabled"], "host": smtp["host"]},
            )
        except Exception:
            pass

        return await self.get_smtp(db, organization, current_user)

    # A *delivered* test costs the org a message and lands in someone's inbox, so
    # successful sends are throttled. A rejected one delivers nothing, and an
    # admin fixing a password should not be made to wait between attempts — so
    # only success starts the clock. Keyed per org, in-process: a courtesy
    # throttle against inbox spam, not a security control.
    _SMTP_TEST_COOLDOWN_SECONDS = 10
    _smtp_test_last_send: dict = {}

    async def test_smtp(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        data=None,
    ) -> dict:
        """Send a real test email through the org's configured transport.

        This deliberately *sends* rather than probing connect+auth. A probe
        cannot see the failures that actually bite — a relay that refuses the
        envelope sender, one that declines to relay to the recipient, a missing
        From address — so a connect-only check reports "Connection OK" for
        configurations that never deliver a single message.

        It runs the production path (``resolve_outbound`` → ``build_email`` →
        ``send_message``), not a parallel implementation, so whatever it proves
        is true of real mail. It also reports *which* transport carried the
        message, which is the only way to notice that mail an admin believes is
        going through their relay is really going out via bow-config.
        """
        import time

        from app.services.email.sender import STAGE_CONFIG
        from app.services.email_client_resolver import resolve_outbound
        from app.services.notification_service import notification_service

        own_address = (current_user.email or "").strip()
        recipient = (getattr(data, "to", None) or "").strip() or own_address
        if not recipient:
            return {
                "success": False, "source": "none", "stage": STAGE_CONFIG,
                "error": "your account has no email address to send the test to",
            }
        # Only the caller's own address: this endpoint sends real mail through
        # the org's relay, and an arbitrary recipient would make it a spam relay
        # for anyone holding manage_settings.
        if recipient.lower() != own_address.lower():
            raise HTTPException(
                status_code=400,
                detail="The test email can only be sent to your own address",
            )

        org_key = str(organization.id)
        last = self._smtp_test_last_send.get(org_key)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < self._SMTP_TEST_COOLDOWN_SECONDS:
                wait = int(self._SMTP_TEST_COOLDOWN_SECONDS - elapsed) + 1
                raise HTTPException(
                    status_code=429,
                    detail=f"Please wait {wait}s before sending another test email",
                )

        resolved = await resolve_outbound(db, org_key, purpose="system")
        if resolved.source == "none":
            return {
                "success": False, "source": "none", "stage": STAGE_CONFIG,
                "error": "no SMTP server is configured for this organization",
            }

        transport = {
            "org_smtp": "this organization's own SMTP server",
            "global": "the globally configured SMTP server",
        }.get(resolved.source, resolved.source)
        subject = "BOW — SMTP test"
        body = (
            f"This is a test message from BOW, sent to confirm that "
            f"{organization.name or 'your organization'}'s system email is working.\n\n"
            f"Sent via: {transport}\n"
            f"From: {resolved.from_address}\n\n"
            f"If you received this, invites, report shares and scheduled report "
            f"results will be delivered the same way."
        )

        result = await notification_service.send_custom_email(
            recipients=[recipient],
            subject=subject,
            body=body,
            subtype="plain",
            timeout=25,
            db=db,
            organization_id=org_key,
            purpose="system",
        )

        if result.status == "sent":
            now = time.monotonic()
            # Drop expired entries as we go, so a long-lived process serving many
            # organizations does not accumulate one dict entry per org forever.
            for key, stamp in list(self._smtp_test_last_send.items()):
                if now - stamp >= self._SMTP_TEST_COOLDOWN_SECONDS:
                    self._smtp_test_last_send.pop(key, None)
            self._smtp_test_last_send[org_key] = now

        try:
            await audit_service.log(
                db=db, organization_id=org_key,
                action="settings.org_smtp_tested", user_id=str(current_user.id),
                resource_type="organization_settings", resource_id=org_key,
                details={"source": result.source, "status": result.status},
            )
        except Exception:
            pass

        return {
            "success": result.status == "sent",
            "source": result.source,
            "stage": result.stage,
            "recipient": recipient,
            "from_address": resolved.from_address,
            "error": result.error,
            # Kept for older clients that read the flat "smtp" string.
            "smtp": "ok" if result.status == "sent" else (result.error or "failed"),
        }

    async def get_locale(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Return the org's locale override + system default + enabled list."""
        from app.settings.config import settings as app_settings
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("locale")
        i18n = app_settings.bow_config.i18n
        return {
            "org_locale": raw if raw in i18n.enabled_locales else None,
            "default_locale": i18n.default_locale,
            "enabled_locales": list(i18n.enabled_locales),
            "effective_locale": raw if raw in i18n.enabled_locales else i18n.default_locale,
        }

    async def update_locale(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        locale: str | None,
    ) -> dict:
        """Set or clear the org locale override. None/empty clears to system default."""
        from app.settings.config import settings as app_settings
        i18n = app_settings.bow_config.i18n

        new_locale: str | None
        if locale in (None, ""):
            new_locale = None
        elif locale in i18n.enabled_locales:
            new_locale = locale
        else:
            raise HTTPException(
                status_code=422,
                detail=f"Locale '{locale}' is not enabled. Enabled: {i18n.enabled_locales}",
            )

        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        if current_config.get("locale") != new_locale:
            current_config["locale"] = new_locale
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)

            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.locale_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    details={"locale": new_locale},
                )
            except Exception:
                pass

        return {
            "org_locale": new_locale,
            "default_locale": i18n.default_locale,
            "enabled_locales": list(i18n.enabled_locales),
            "effective_locale": new_locale or i18n.default_locale,
        }

    async def get_connection_alerts(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Whether this org sends 'connection is down/back' alert emails.

        The in-app inbox notification is always delivered; this governs only
        the email nudge layered on top. Default off — an admin opts in."""
        from app.services.connection_alerts import EMAIL_ENABLED_KEY
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get(EMAIL_ENABLED_KEY)
        return {"email_enabled": False if raw is None else bool(raw)}

    async def update_connection_alerts(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        email_enabled: bool,
    ) -> dict:
        """Turn connection-alert emails on/off for the whole org."""
        from app.services.connection_alerts import EMAIL_ENABLED_KEY
        value = bool(email_enabled)
        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        if current_config.get(EMAIL_ENABLED_KEY) != value:
            current_config[EMAIL_ENABLED_KEY] = value
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.connection_alerts_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    details={"email_enabled": value},
                )
            except Exception:
                pass
        return {"email_enabled": value}

    # -- Notify recipients outside the organization ----------------------------

    async def get_notify_recipient_policy(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> NotifyRecipientPolicySchema:
        """Which outside domains the agent may notify (off by default)."""
        from app.services.notify_recipient_policy import policy_from_config

        settings = await self.get_settings(db, organization, current_user)
        return NotifyRecipientPolicySchema(**policy_from_config(settings.config))

    async def update_notify_recipient_policy(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        policy: NotifyRecipientPolicySchema,
    ) -> NotifyRecipientPolicySchema:
        """Validate and store the domains the agent may notify.

        Domains are lower-cased, trimmed and de-duplicated; an address, a
        wildcard or a name without a dot is refused. Turning the setting on
        needs at least one domain. The domains are kept while it is off, so
        switching it back on restores them.
        """
        from app.errors import AppError, ErrorCode
        from app.services.notify_recipient_policy import (
            CONFIG_KEY, InvalidDomain, normalize_domains, policy_from_config,
        )

        try:
            domains = normalize_domains(policy.allowed_domains)
        except InvalidDomain as e:
            raise AppError.bad_request(
                ErrorCode.ORGANIZATION_NOTIFY_DOMAIN_INVALID,
                f"Invalid domain: {e.raw!r}",
                domain=str(e.raw),
            )
        enabled = bool(policy.enabled)
        if enabled and not domains:
            raise AppError.bad_request(
                ErrorCode.ORGANIZATION_NOTIFY_DOMAINS_REQUIRED,
                "Add at least one domain before turning this on.",
            )

        settings = await self.get_settings(db, organization, current_user)
        before = policy_from_config(settings.config)
        after = {"enabled": enabled, "allowed_domains": domains}
        if before != after:
            current_config = dict(settings.config or {})
            current_config[CONFIG_KEY] = after
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.notify_recipients_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    details=after,
                )
            except Exception:
                pass
        return NotifyRecipientPolicySchema(**after)

    # -- Welcome email ---------------------------------------------------------

    _WELCOME_TEST_COOLDOWN_SECONDS = 10
    _welcome_test_last_send: dict = {}

    def _welcome_email_response(self, config: dict | None) -> dict:
        from app.services.email_copy import (
            DEFAULT_WELCOME_BODY, DEFAULT_WELCOME_HTML, DEFAULT_WELCOME_SUBJECT,
            WELCOME_PLACEHOLDERS,
        )
        from app.services.welcome_email import read_welcome_settings
        return {
            **read_welcome_settings(config),
            "default_subject": DEFAULT_WELCOME_SUBJECT,
            "default_body": DEFAULT_WELCOME_BODY,
            "default_html": DEFAULT_WELCOME_HTML,
            "placeholders": list(WELCOME_PLACEHOLDERS),
        }

    async def get_welcome_email(self, db: AsyncSession, organization: Organization, current_user: User) -> dict:
        """The org's welcome-email wording (custom subject/body, or defaults)."""
        settings = await self.get_settings(db, organization, current_user)
        return self._welcome_email_response(settings.config)

    async def update_welcome_email(
        self, db: AsyncSession, organization: Organization, current_user: User, data,
    ) -> dict:
        """Save the wording. Blank wording, or wording identical to the
        default, is stored as "not customized" so later default copy changes
        still reach the organization."""
        from app.services.email_copy import (
            DEFAULT_WELCOME_BODY, DEFAULT_WELCOME_HTML, DEFAULT_WELCOME_SUBJECT,
        )
        from app.services.welcome_email import WELCOME_EMAIL_KEY

        def _clean(value, default):
            if not isinstance(value, str) or not value.strip():
                return None
            if value.strip() == default.strip():
                return None
            return value

        new_value = {
            "custom": bool(data.custom),
            "format": "html" if data.format == "html" else "text",
            "subject": _clean(data.subject, DEFAULT_WELCOME_SUBJECT),
            "body": _clean(data.body, DEFAULT_WELCOME_BODY),
            # Stored as written; cleaned each time it is rendered, so the
            # admin's source is never rewritten under them.
            "html": _clean(data.html, DEFAULT_WELCOME_HTML),
        }
        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        if current_config.get(WELCOME_EMAIL_KEY) != new_value:
            current_config[WELCOME_EMAIL_KEY] = new_value
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.welcome_email_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    # Whether the wording is custom, not the wording itself.
                    details={
                        "custom": new_value["custom"],
                        "format": new_value["format"],
                        "custom_subject": new_value["subject"] is not None,
                        "custom_body": new_value["body"] is not None,
                        "custom_html": new_value["html"] is not None,
                    },
                )
            except Exception:
                pass
        return self._welcome_email_response(settings.config)

    async def preview_welcome_email(
        self, db: AsyncSession, organization: Organization, current_user: User, draft,
    ) -> dict:
        """The welcome email the caller would get, rendered from ``draft``
        (unsaved wording; empty parts use the default)."""
        from app.services.welcome_email import build_welcome_email
        subject, body, html = await build_welcome_email(
            db, current_user, str(organization.id),
            custom={
                "subject": draft.subject, "body": draft.body,
                "format": draft.format, "html": draft.html,
            },
        )
        return {"subject": subject, "body": body, "html": html}

    async def test_welcome_email(
        self, db: AsyncSession, organization: Organization, current_user: User, draft,
    ) -> dict:
        """Send the rendered ``draft`` to the caller's own address only."""
        import time
        from app.services.notification_service import notification_service
        from app.services.email_client_resolver import is_outbound_available

        recipient = (current_user.email or "").strip()
        if not recipient:
            return {"success": False, "error": "your account has no email address to send the test to"}

        org_key = str(organization.id)
        last = self._welcome_test_last_send.get(org_key)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < self._WELCOME_TEST_COOLDOWN_SECONDS:
                wait = int(self._WELCOME_TEST_COOLDOWN_SECONDS - elapsed) + 1
                raise HTTPException(status_code=429, detail=f"Please wait {wait}s before sending another test email")

        if not await is_outbound_available(db, org_key, purpose="system"):
            return {"success": False, "recipient": recipient,
                    "error": "no SMTP server is configured for this organization"}

        rendered = await self.preview_welcome_email(db, organization, current_user, draft)
        result = await notification_service.send_custom_email(
            recipients=[recipient],
            subject=rendered["subject"],
            body=rendered["body"],
            subtype="plain",
            html_alternative=rendered["html"],
            timeout=25,
            db=db,
            organization_id=org_key,
            purpose="system",
        )
        if result.status == "sent":
            now = time.monotonic()
            for key, stamp in list(self._welcome_test_last_send.items()):
                if now - stamp >= self._WELCOME_TEST_COOLDOWN_SECONDS:
                    self._welcome_test_last_send.pop(key, None)
            self._welcome_test_last_send[org_key] = now
        return {
            "success": result.status == "sent",
            "recipient": recipient,
            "error": None if result.status == "sent" else (result.error or "failed"),
        }

    async def get_dashboard_schema_alerts(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Whether the people told that a schema change affects published
        dashboards also get an email. The inbox notification always goes;
        default off -- an admin opts in."""
        from app.services.dashboard_dependencies import EMAIL_ENABLED_KEY
        settings = await self.get_settings(db, organization, current_user)
        return {"email_enabled": bool((settings.config or {}).get(EMAIL_ENABLED_KEY, False))}

    async def update_dashboard_schema_alerts(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        email_enabled: bool,
    ) -> dict:
        """Turn dashboard schema-alert emails on/off for the whole org."""
        from app.services.dashboard_dependencies import EMAIL_ENABLED_KEY
        value = bool(email_enabled)
        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        if current_config.get(EMAIL_ENABLED_KEY) != value:
            current_config[EMAIL_ENABLED_KEY] = value
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.dashboard_schema_alerts_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    details={"email_enabled": value},
                )
            except Exception:
                pass
        return {"email_enabled": value}

    async def get_timezone(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Return the org's timezone override + the effective tz (UTC fallback)."""
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("timezone")
        from app.services.reindex_schedule import resolve_timezone
        effective = resolve_timezone(raw).key
        return {
            "org_timezone": raw,
            "default_timezone": "UTC",
            "effective_timezone": effective,
        }

    async def update_timezone(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        timezone: str | None,
    ) -> dict:
        """Set or clear the org timezone. None/empty clears to UTC default."""
        from zoneinfo import available_timezones

        new_tz: str | None
        if timezone in (None, ""):
            new_tz = None
        elif timezone in available_timezones():
            new_tz = timezone
        else:
            raise HTTPException(
                status_code=422,
                detail=f"Timezone '{timezone}' is not a valid IANA timezone.",
            )

        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        if current_config.get("timezone") != new_tz:
            current_config["timezone"] = new_tz
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)

            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.timezone_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    details={"timezone": new_tz},
                )
            except Exception:
                pass

        return {
            "org_timezone": new_tz,
            "default_timezone": "UTC",
            "effective_timezone": new_tz or "UTC",
        }

    async def get_week_start(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Return the org's first-day-of-week override + the effective value.

        ``effective_week_start`` resolves None/"auto" against the org locale
        (Hebrew/Arabic -> Sunday, otherwise Monday) so the settings UI can show
        what the AI will actually use.
        """
        from app.ai.agents.planner.clock import resolve_first_weekday, _WEEKDAYS
        settings = await self.get_settings(db, organization, current_user)
        raw = (settings.config or {}).get("week_start")
        locale = (settings.config or {}).get("locale")
        effective = _WEEKDAYS[resolve_first_weekday(raw, locale)].lower()
        return {
            "org_week_start": raw,
            "options": list(self._WEEK_START_OPTIONS),
            "effective_week_start": effective,
        }

    _WEEK_START_OPTIONS = ("sunday", "monday", "saturday")

    async def update_week_start(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        week_start: str | None,
    ) -> dict:
        """Set or clear the org first-day-of-week. None/empty/"auto" -> derive from locale."""
        new_week_start: str | None
        if week_start in (None, "", "auto"):
            new_week_start = None
        elif isinstance(week_start, str) and week_start.lower() in self._WEEK_START_OPTIONS:
            new_week_start = week_start.lower()
        else:
            raise HTTPException(
                status_code=422,
                detail=f"week_start must be one of {self._WEEK_START_OPTIONS}, 'auto', or null.",
            )

        settings = await self.get_settings(db, organization, current_user)
        current_config = dict(settings.config or {})
        if current_config.get("week_start") != new_week_start:
            current_config["week_start"] = new_week_start
            settings.config = current_config
            settings.updated_at = datetime.utcnow()
            flag_modified(settings, "config")
            db.add(settings)
            await db.commit()
            await db.refresh(settings)

            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="settings.week_start_updated",
                    user_id=str(current_user.id),
                    resource_type="organization_settings",
                    resource_id=str(settings.id),
                    details={"week_start": new_week_start},
                )
            except Exception:
                pass

        from app.ai.agents.planner.clock import resolve_first_weekday, _WEEKDAYS
        locale = current_config.get("locale")
        effective = _WEEKDAYS[resolve_first_weekday(new_week_start, locale)].lower()
        return {
            "org_week_start": new_week_start,
            "options": list(self._WEEK_START_OPTIONS),
            "effective_week_start": effective,
        }

    async def update_ai_feature(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        feature_name: str,
        # Changed parameter name from 'enabled' to 'value'
        new_value: bool # Assuming this endpoint is for boolean toggles
    ):
        """Update a specific AI feature setting's value"""
        settings = await self.get_settings(db, organization, current_user)
        if settings.config is None: settings.config = {} # Ensure config exists

        # Get the feature configuration using the model's method
        feature = settings.get_config(feature_name)

        if not isinstance(feature, FeatureConfig):
             # Might be a non-feature config, or doesn't exist
             schema_config = OrganizationSettingsConfig()
             if feature_name in schema_config.ai_features:
                 # Feature exists in schema but not DB, use default
                 feature = schema_config.ai_features[feature_name]
             else:
                 raise HTTPException(status_code=404, detail=f"Feature '{feature_name}' not found or is not a valid feature configuration.")


        if not feature.editable or feature.state == FeatureState.LOCKED:
            raise HTTPException(
                status_code=403,
                detail=f"Feature '{feature_name}' cannot be modified."
            )

        # Update the feature's value
        feature.value = new_value
        # State will be updated automatically by FeatureConfig validator/dict if it's not LOCKED

        # Update the config in the database
        if "ai_features" not in settings.config or not isinstance(settings.config.get("ai_features"), dict):
            settings.config["ai_features"] = {}

        # Store the updated feature as a dict
        settings.config["ai_features"][feature_name] = feature.dict()

        flag_modified(settings, "config")
        db.add(settings)
        await db.commit()
        await db.refresh(settings)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="settings.ai_feature_toggled",
                user_id=str(current_user.id),
                resource_type="organization_settings",
                resource_id=str(settings.id),
                details={"feature_name": feature_name, "value": new_value},
            )
        except Exception:
            pass

        try:
            await telemetry.capture(
                "ai_feature_updated",
                {"feature_name": feature_name, "new_value": new_value},
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        return settings


def _embedded_signup_role(organization_id) -> Optional[str]:
    """The host application's role when this sign-in runs inside its embedded
    sign-in window for this org (see app.core.workspace_access). A host gives
    the people it creates its own role (app_user or member); the org default
    must not widen that, so it wins over both resolvers below."""
    from app.core.workspace_access import current_signup_intent
    intent = current_signup_intent()
    if intent is not None and intent.organization_id == str(organization_id):
        return intent.role
    return None


async def resolve_default_member_role(db: AsyncSession, organization_id: str) -> str:
    """Return the org-wide default role for a new member, falling back to "member".

    The single source of truth for the role a person gets when they join an
    organization without an admin choosing one: the Add-member modal and API,
    the CSV import, SSO/SAML/LDAP first sign-in, SCIM and directory group
    sync, and (unless overridden) domain signup. Inside a host application's
    embedded sign-in window the host's role wins instead. The stored name may be a system role or one of the org's custom
    roles. A name that no longer resolves (the custom role was deleted) falls
    back to "member" rather than provisioning someone with no role at all.

    Lightweight read keyed by org id (mirrors auth._org_signup_policy): no
    permission check and no settings-sync side effects, so it is safe to call
    from sign-in and provisioning paths.
    """
    embedded = _embedded_signup_role(organization_id)
    if embedded is not None:
        return embedded
    return await stored_default_member_role(db, organization_id)


async def stored_default_member_role(db: AsyncSession, organization_id: str) -> str:
    """The org's configured default member role as provisioning applies it:
    the stored name if it still resolves to an assignable role, else "member".
    No request context: the settings read shows exactly this."""
    res = await db.execute(
        select(OrganizationSettings).where(
            OrganizationSettings.organization_id == organization_id
        )
    )
    settings = res.scalar_one_or_none()
    raw = (settings.config or {}).get("default_member_role") if settings else None
    name = str(raw).strip() if raw and str(raw).strip() else "member"
    if name == "member":
        return name
    from app.core.permission_resolver import resolve_assignable_role
    if await resolve_assignable_role(db, str(organization_id), name) is None:
        return "member"
    return name


async def resolve_signup_role(
    db: AsyncSession, organization_id: str, policy: Optional[dict] = None,
) -> str:
    """Role for someone admitted by the org's domain-signup policy.

    ``signup_policy.auto_invite_role`` is an optional override: empty (the
    default) means "use the organization's default member role". A stored
    override that no longer resolves falls back to the default too.
    """
    embedded = _embedded_signup_role(organization_id)
    if embedded is not None:
        return embedded
    override = str((policy or {}).get("auto_invite_role") or "").strip()
    if override:
        from app.core.permission_resolver import resolve_assignable_role
        if await resolve_assignable_role(db, str(organization_id), override) is not None:
            return override
    return await resolve_default_member_role(db, organization_id)
