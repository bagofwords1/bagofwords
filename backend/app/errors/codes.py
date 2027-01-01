"""Machine-readable error codes for client-side localization.

Each code maps to an `errors.<code>` key in the frontend locale catalogs
(see locales/en.json). Keep codes dotted and namespaced by resource so the
frontend catalog stays organized.
"""
from enum import Enum


class ErrorCode(str, Enum):
    CATALOG_DISCOVERY_INCOMPLETE = "catalog_discovery_incomplete"
    APPLICATION_NOT_FOUND = "APPLICATION_NOT_FOUND"
    APPLICATION_CAPABILITY_EXISTS = "APPLICATION_CAPABILITY_EXISTS"
    APPLICATION_AGENTS_INVALID = "APPLICATION_AGENTS_INVALID"
    APPLICATION_AGENT_FORBIDDEN = "APPLICATION_AGENT_FORBIDDEN"
    APPLICATION_MANAGEMENT_FORBIDDEN = "APPLICATION_MANAGEMENT_FORBIDDEN"
    INSTRUCTION_APPLICATIONS_INVALID = "INSTRUCTION_APPLICATIONS_INVALID"
    INSTRUCTION_CHANNELS_INVALID = "INSTRUCTION_CHANNELS_INVALID"
    INSTRUCTION_CHANGED = "instruction.changed"
    INSTRUCTION_STORE_BUSY = "instruction.store_busy"
    SAML_UNAVAILABLE = "saml_unavailable"
    SAML_LOGIN_FAILED = "saml_login_failed"
    ARTIFACT_RESOURCE_VALIDATION = "ARTIFACT_RESOURCE_VALIDATION"
    ARTIFACT_RESOURCE_NOT_FOUND = "ARTIFACT_RESOURCE_NOT_FOUND"
    ARTIFACT_RESOURCE_FORBIDDEN = "ARTIFACT_RESOURCE_FORBIDDEN"
    ARTIFACT_RESOURCE_UNAUTHENTICATED = "ARTIFACT_RESOURCE_UNAUTHENTICATED"
    ARTIFACT_RESOURCE_CONFLICT = "ARTIFACT_RESOURCE_CONFLICT"
    ARTIFACT_RESOURCE_QUOTA_EXCEEDED = "ARTIFACT_RESOURCE_QUOTA_EXCEEDED"
    ARTIFACT_RESOURCE_RATE_LIMITED = "ARTIFACT_RESOURCE_RATE_LIMITED"
    ARTIFACT_RESOURCE_UNAVAILABLE = "ARTIFACT_RESOURCE_UNAVAILABLE"
    ARTIFACT_RESOURCE_INTERRUPTED = "ARTIFACT_RESOURCE_INTERRUPTED"
    ARTIFACT_RESOURCE_ABORTED = "ARTIFACT_RESOURCE_ABORTED"
    ARTIFACT_RESOURCE_UNSUPPORTED_VERSION = "ARTIFACT_RESOURCE_UNSUPPORTED_VERSION"
    # Generic
    VALIDATION = "validation"
    INVALID_JSON = "body.invalid_json"
    INTERNAL = "generic"

    # Authentication / authorization
    UNAUTHORIZED = "unauthorized"
    ACCESS_DENIED = "access.denied"
    # An app user (a member without access_workspace) reached for the workspace.
    WORKSPACE_ACCESS_REQUIRED = "workspace.access_required"
    ACCOUNT_DISABLED = "account.disabled"
    API_KEY_INVALID = "api_key.invalid"
    API_KEY_DISABLED_BY_ORG = "api_key.disabled_by_org"
    API_KEY_LIFETIME_TOO_LONG = "api_key.lifetime_too_long"
    VERIFICATION_INVALID = "verification.invalid"

    # Secrets
    SECRET_NOT_FOUND = "secret.not_found"
    SECRET_FORBIDDEN = "secret.forbidden"
    SECRET_NAME_TAKEN = "secret.name_taken"
    SECRET_NAME_INVALID = "secret.name_invalid"
    SECRET_VALUE_INVALID = "secret.value_invalid"
    SECRET_ACCESS_INVALID = "secret.access_invalid"
    # Harnesses
    HARNESS_NOT_FOUND = "harness.not_found"
    HARNESS_FORBIDDEN = "harness.forbidden"
    HARNESS_NAME_TAKEN = "harness.name_taken"
    HARNESS_CONFIG_INVALID = "harness.config_invalid"
    HARNESS_AGENT_FORBIDDEN = "harness.agent_forbidden"
    HARNESS_DEFAULT_MUST_BE_GLOBAL = "harness.default_must_be_global"
    HARNESS_NOT_AVAILABLE = "harness.not_available"
    HARNESS_SETTING_LOCKED = "harness.setting_locked"
    HARNESS_SETTING_LOOSER = "harness.setting_looser"
    HARNESS_PUBLISH_FORBIDDEN = "harness.publish_forbidden"
    HARNESS_DECISION_NOT_FOUND = "harness.decision_not_found"
    HARNESS_DECISION_LOCKED = "harness.decision_locked"
    HARNESS_DECISION_LIMIT = "harness.decision_limit"
    HARNESS_DECISION_TARGET_INVALID = "harness.decision_target_invalid"
    JUDGE_QUESTION_NOT_FOUND = "judge.question_not_found"
    JUDGE_QUESTION_LIMIT = "judge.question_limit"

    # Organization
    ORG_NOT_FOUND = "organization.not_found"
    ORG_HEADER_REQUIRED = "organization.required"
    LOCALE_INVALID = "locale.invalid"
    MCP_DISABLED = "mcp.disabled"
    SHARING_PUBLIC_DISABLED = "sharing.public_disabled"
    SHARING_ORG_WIDE_NOT_ALLOWED = "sharing.org_wide_not_allowed"
    MCP_DYNAMIC_PARAMS_INVALID = "mcp.dynamic_params_invalid"
    CONNECTION_USER_HEADERS_INVALID = "connection.user_headers_invalid"

    # Host applications and embedded artifacts
    HOST_APP_NOT_FOUND = "host_app.not_found"
    HOST_APP_DISABLED = "host_app.disabled"
    HOST_APP_CONFIG_INVALID = "host_app.config_invalid"
    HOST_APP_REVISION_CONFLICT = "host_app.revision_conflict"
    EMBED_NOT_ALLOWED = "embed.not_allowed"
    EMBED_ASSERTION_INVALID = "embed.assertion_invalid"
    EMBED_ASSERTION_REPLAYED = "embed.assertion_replayed"
    EMBED_IDENTITY_UNMAPPED = "embed.identity_unmapped"
    EMBED_IDENTITY_AMBIGUOUS = "embed.identity_ambiguous"
    EMBED_IDENTITY_UNAVAILABLE = "embed.identity_unavailable"
    EMBED_USER_INACTIVE = "embed.user_inactive"
    EMBED_SESSION_INVALID = "embed.session_invalid"
    CONVERSATION_NOT_FOUND = "conversation.not_found"
    CONVERSATION_UNAVAILABLE = "conversation.unavailable"
    CONVERSATION_AGENT_FORBIDDEN = "conversation.agent_forbidden"
    CONVERSATION_LIMIT = "conversation.limit"
    CONVERSATION_NO_AGENTS = "conversation.no_agents"

    # Per-user prompt rate limit (AI settings → prompt_rate_limit_per_*), HTTP 429.
    PROMPT_RATE_LIMITED = "prompt.rate_limited"

    # License seat caps (app/core/seats.py), HTTP 402.
    LICENSE_BUILDER_SEAT_LIMIT = "license.builder_seat_limit"
    LICENSE_REGULAR_SEAT_LIMIT = "license.regular_seat_limit"
    LICENSE_USER_LIMIT = "license.user_limit"

    # Agent bundle import (the zip produced by "Export agent")
    AGENT_IMPORT_INVALID_BUNDLE = "agent_import.invalid_bundle"
    AGENT_IMPORT_NAME_TAKEN = "agent_import.name_taken"
    AGENT_IMPORT_NO_CONNECTION = "agent_import.no_connection"
    AGENT_IMPORT_FAILED = "agent_import.failed"

    # Licensing / features
    FEATURE_LOCKED = "feature.locked"
    ENTERPRISE_REQUIRED = "license.enterprise_required"

    # Audit log streams / export
    AUDIT_STREAM_NOT_FOUND = "audit_stream.not_found"
    AUDIT_STREAM_INVALID_DESTINATION = "audit_stream.invalid_destination"
    AUDIT_STREAM_MISSING_FIELD = "audit_stream.missing_field"
    AUDIT_STREAM_INVALID_FIELD = "audit_stream.invalid_field"
    AUDIT_EXPORT_TOO_LARGE = "audit_log.export_too_large"

    # Resources (common CRUD)
    REPORT_NOT_FOUND = "report.not_found"
    REPORT_DELETED = "report.deleted"
    COMPLETION_NOT_FOUND = "completion.not_found"
    # Broadcasts (/api/broadcasts, create_broadcast tool)
    BROADCASTS_DISABLED = "broadcast.disabled"
    BROADCAST_NOT_FOUND = "broadcast.not_found"
    BROADCAST_INVALID = "broadcast.invalid"
    BROADCAST_LIMIT = "broadcast.limit"
    BROADCAST_RUN_STATE = "broadcast.run_state"
    # Rewind (POST /api/reports/{id}/rewind)
    REWIND_TARGET_NOT_FOUND = "rewind.target_not_found"
    REWIND_INVALID_TARGET = "rewind.invalid_target"
    REWIND_RUN_IN_PROGRESS = "rewind.run_in_progress"
    REVIEW_ITEM_NOT_FOUND = "review_item.not_found"
    ENTITY_NOT_FOUND = "entity.not_found"
    ENTITY_RUN_FAILED = "entity.run_failed"
    # The same, when a date or number the reader typed was not accepted.
    ENTITY_VALUE_FORMAT = "entity.value_format"
    ENTITY_VALUE_FORMAT_NAMED = "entity.value_format_named"
    ENTITY_MONITORING_RUN_REFUSED = "entity.monitoring_run_refused"
    ENTITY_ACCESS_RULE_REFUSED = "entity.access_rule_refused"
    ARTIFACT_NOT_FOUND = "artifact.not_found"
    DASHBOARD_NOT_PUBLISHED = "dashboard.not_published"
    DASHBOARD_SHARE_REQUIRES_PUBLISH = "dashboard.share_requires_publish"
    # A migrated conversation's old API with no dashboard to act on (phase 9).
    DASHBOARD_CONVERSATION_MOVED = "dashboard.conversation_moved"
    DASHBOARD_RLS_REQUIRES_VIEWER = "dashboard.rls_requires_viewer"
    DASHBOARD_EXPORT_WITHHELD = "dashboard.export_withheld"
    DASHBOARD_EXPORT_NEEDS_RUN = "dashboard.export_needs_run"
    DASHBOARD_EXPORT_UNAVAILABLE = "dashboard.export_unavailable"
    DASHBOARD_PUBLISH_IN_PROGRESS = "dashboard.publish_in_progress"
    DASHBOARD_REFRESH_IN_PROGRESS = "dashboard.refresh_in_progress"
    DASHBOARD_VERSION_NOT_PUBLISHABLE = "dashboard.version_not_publishable"
    DASHBOARD_PUBLISH_PUBLIC_MONITORING = "dashboard.publish_public_monitoring"
    DASHBOARD_PUBLISH_CONNECTION = "dashboard.publish_connection"
    DASHBOARD_PUBLISH_CHARTS_FAILED = "dashboard.publish_charts_failed"
    DASHBOARD_PUBLISH_CHARTS_RUNNING = "dashboard.publish_charts_running"
    # Publishing stopped on an unexpected error: the step it stopped at and
    # the kind of error (dashboard_publish.publish_failed).
    DASHBOARD_PUBLISH_FAILED = "dashboard.publish_failed"
    DASHBOARD_EDIT_FIRST = "dashboard.edit_first"
    DASHBOARD_SLUG_INVALID = "dashboard.slug_invalid"
    DASHBOARD_SLUG_TAKEN = "dashboard.slug_taken"
    # Collaborative dashboards (collab01)
    DASHBOARD_CREATOR_PUBLISH_OWNER_ONLY = "dashboard.creator_publish_owner_only"
    DASHBOARD_PUBLISHED_SINCE = "dashboard.published_since"
    DASHBOARD_JOIN_NO_ACCESS = "dashboard.join_no_access"
    DASHBOARD_DRAFT_NAME_TAKEN = "dashboard.draft_name_taken"
    DASHBOARD_RELEASE_NOT_KEPT = "dashboard.release_not_kept"
    DASHBOARD_TRANSFER_NOT_EDITOR = "dashboard.transfer_not_editor"
    DASHBOARD_PUBLIC_OWNER_ONLY = "dashboard.public_owner_only"
    # An agent folder that still holds something, deleted without saying what
    # should happen to it.
    AGENT_FOLDER_NOT_EMPTY = "folder.not_empty"
    # Dashboard folders (dashfold01)
    FOLDER_NOT_FOUND = "dashboard_folder.not_found"
    FOLDER_NAME_TAKEN = "dashboard_folder.name_taken"
    FOLDER_CYCLE = "dashboard_folder.cycle"
    FOLDER_TOO_DEEP = "dashboard_folder.too_deep"
    FOLDER_LIMIT = "dashboard_folder.limit"
    FOLDER_FORBIDDEN = "dashboard_folder.forbidden"
    FOLDER_AUDIENCE_CONFIRM = "dashboard_folder.audience_confirm"
    FOLDER_SHARE_INVALID = "dashboard_folder.share_invalid"
    FOLDER_OWNER_INVALID = "dashboard_folder.owner_invalid"
    FOLDER_ACCESS_REQUEST_PENDING = "dashboard_folder.access_request_pending"
    # Request-to-view a dashboard (access requests)
    ACCESS_REQUEST_DISABLED = "access_request.disabled"
    ACCESS_REQUEST_NOT_ALLOWED = "access_request.not_allowed"
    ACCESS_REQUEST_ALREADY_HAS_ACCESS = "access_request.already_has_access"
    ACCESS_REQUEST_PENDING = "access_request.pending"
    ACCESS_REQUEST_TOO_SOON = "access_request.too_soon"
    ACCESS_REQUEST_NO_APPROVERS = "access_request.no_approvers"
    ACCESS_REQUEST_NOT_FOUND = "access_request.not_found"
    ACCESS_REQUEST_ALREADY_DECIDED = "access_request.already_decided"
    FILE_NOT_FOUND = "file.not_found"
    FILE_IN_USE = "file.in_use"
    FILE_REPLACE_SHARED = "file.replace_shared"
    FILE_REPLACE_TYPE = "file.replace_type"
    FILE_NO_PREVIOUS = "file.no_previous_version"
    # System logs (Settings → System logs) are instance-wide
    SYSTEM_LOGS_INSTANCE_ADMIN_REQUIRED = "system_logs.instance_admin_required"
    SYSTEM_LOGS_INVALID_RANGE = "system_logs.invalid_range"
    SYSTEM_LOGS_DELETE_FAILED = "system_logs.delete_failed"
    SYSTEM_LOGS_DISABLED = "system_logs.disabled"
    # Agent sandbox operations (app/services/sandbox/errors.py holds the same codes).
    SANDBOX_DISABLED = "sandbox.disabled"
    SANDBOX_FORBIDDEN = "sandbox.forbidden"
    SANDBOX_NO_ENVIRONMENT = "sandbox.no_environment"
    SANDBOX_ENVIRONMENT_NOT_ALLOWED = "sandbox.environment_not_allowed"
    SANDBOX_ENVIRONMENT_IN_USE = "sandbox.environment_in_use"
    SANDBOX_QUOTA_USER = "sandbox.quota_user"
    SANDBOX_QUOTA_TOTAL = "sandbox.quota_total"
    SANDBOX_BUSY = "sandbox.busy"
    SANDBOX_NOT_FOUND = "sandbox.not_found"
    SANDBOX_PACKAGES_NEED_NETWORK = "sandbox.packages_need_network"
    SANDBOX_INPUT_NOT_ALLOWED = "sandbox.input_not_allowed"
    SANDBOX_NAME_TAKEN = "sandbox.name_taken"
    SANDBOX_COMPUTE_NOT_READY = "sandbox.compute_not_ready"
    SANDBOX_COMPUTE_IN_USE = "sandbox.compute_in_use"
    SANDBOX_BOOTSTRAP_RUNNING = "sandbox.bootstrap_running"
    SANDBOX_COMPUTE_NOT_FOUND = "sandbox.compute_not_found"
    SANDBOX_ENVIRONMENT_NOT_FOUND = "sandbox.environment_not_found"
    # The detail of these is the specific reason (which field, which step), so they
    # have no catalog line on purpose: the frontend then shows the detail.
    SANDBOX_INVALID_REQUEST = "sandbox.invalid_request"
    SANDBOX_UNAVAILABLE = "sandbox.unavailable"
    SANDBOX_INVALID_STATE = "sandbox.invalid_state"
    SANDBOX_NO_BACKEND = "sandbox.no_backend"
    SANDBOX_PACKAGE_INSTALL_FAILED = "sandbox.package_install_failed"
    DATA_SOURCE_NOT_FOUND = "data_source.not_found"
    DATA_SOURCE_IN_USE = "data_source.in_use"
    # Handing an agent to a new owner (POST /data_sources/{id}/transfer)
    DATA_SOURCE_TRANSFER_FORBIDDEN = "data_source.transfer_forbidden"
    DATA_SOURCE_TRANSFER_INVALID_TARGET = "data_source.transfer_invalid_target"
    # Unlinking a connection from an agent (DELETE
    # /data_sources/{id}/connections/{cid}): another operation held the rows
    # (lock/statement timeout, deadlock), or the delete failed at a named stage.
    DATA_SOURCE_UNLINK_BUSY = "data_source.unlink_busy"
    DATA_SOURCE_UNLINK_FAILED = "data_source.unlink_failed"
    CONNECTION_NOT_FOUND = "connection.not_found"
    # A connection with live access rules tests only its saved settings
    CONNECTION_PROTECTED_TEST_SAVED_SETTINGS = "connection.protected_test_saved_settings"
    # KMS Lighthouse member credentials (raised only for type kms_lighthouse)
    CONNECTION_KMS_TOKEN_FORMAT = "connection.kms_token_format"
    CONNECTION_KMS_USE_CONNECTION_CREDENTIALS = "connection.kms_use_connection_credentials"
    CONNECTION_KMS_ONLY = "connection.kms_only"
    CONNECTION_KMS_DIAGNOSTICS_RUNNING = "connection.kms_diagnostics_running"
    CONNECTION_KMS_LOGIN_REJECTED = "connection.kms_login_rejected"
    CONNECTION_KMS_LOGIN_PAUSED = "connection.kms_login_paused"
    CONNECTION_KMS_SESSION_REFUSED = "connection.kms_session_refused"
    # Confluence Data Center member credentials (raised only for type confluence_dc)
    CONNECTION_CONFLUENCE_LOGIN_REJECTED = "connection.confluence_login_rejected"
    CONNECTION_CONFLUENCE_LOGIN_CAPTCHA = "connection.confluence_login_captcha"
    # Jira Data Center member credentials (raised only for type jira_dc)
    CONNECTION_JIRA_LOGIN_REJECTED = "connection.jira_login_rejected"
    CONNECTION_JIRA_LOGIN_CAPTCHA = "connection.jira_login_captcha"
    # Teamcenter member credentials (raised only for type teamcenter)
    CONNECTION_TEAMCENTER_LOGIN_REJECTED = "connection.teamcenter_login_rejected"
    # Freshdesk member credentials (raised only for type freshdesk)
    CONNECTION_FRESHDESK_KEY_REJECTED = "connection.freshdesk_key_rejected"
    # SOLIDWORKS PDM member credentials (raised only for type solidworks_pdm)
    CONNECTION_SOLIDWORKS_PDM_LOGIN_REJECTED = "connection.solidworks_pdm_login_rejected"
    CONNECTION_TABLE_NOT_FOUND = "connection.table_not_found"
    # Connection Queries view (query_executions)
    CONNECTION_QUERY_NOT_FOUND = "connection.query_not_found"
    CONNECTION_QUERY_FINISHED = "connection.query_finished"
    CONNECTION_QUERY_NOT_KILLABLE = "connection.query_not_killable"
    TABLE_PREVIEW_UNSUPPORTED = "connection.table_preview_unsupported"
    TABLE_PREVIEW_FAILED = "connection.table_preview_failed"
    USER_NOT_FOUND = "user.not_found"
    MEMBERSHIP_NOT_FOUND = "membership.not_found"
    MEMBERSHIP_EMAIL_INVALID = "membership.email_invalid"
    SERVICE_ACCOUNT_NAME_TAKEN = "service_account.name_taken"
    ROLE_NOT_FOUND = "role.not_found"
    ROLE_NAME_TAKEN = "role.name_taken"
    ROLE_APP_USER_NO_WORKSPACE = "role.app_user_no_workspace"
    GROUP_NOT_FOUND = "group.not_found"
    GROUP_NAME_TAKEN = "group.name_taken"
    GROUP_MANAGED_BY_SCIM = "group.managed_by_scim"
    GROUP_MANAGED_EXTERNALLY = "group.managed_externally"
    GROUP_MANAGER_NOT_MEMBER = "group.manager_not_member"
    GROUP_MANAGER_PROTECTED = "group.manager_protected"
    INSTRUCTION_NOT_FOUND = "instruction.not_found"
    INSTRUCTION_VERSION_NOT_FOUND = "instruction.version_not_found"
    INSTRUCTION_LABEL_NOT_FOUND = "instruction.label_not_found"
    INSTRUCTION_DIRECTORY_NOT_FOUND = "instruction.directory_not_found"
    INSTRUCTION_WOULD_HAVE_NO_TARGET = "instruction.would_have_no_target"
    INSTRUCTION_IMPORT_INVALID_FILE = "instruction_import.invalid_file"
    INSTRUCTION_IMPORT_TOO_LARGE = "instruction_import.too_large"
    INSTRUCTION_IMPORT_EMPTY = "instruction_import.empty"
    INTEGRATION_NOT_FOUND = "integration.not_found"
    INTEGRATION_CONNECTED_ELSEWHERE = "integration.connected_elsewhere"

    # Organizations
    ORGANIZATION_MULTIPLE_NOT_ENABLED = "organization.multiple_not_enabled"
    ORGANIZATION_CREATE_INSTANCE_ADMIN_REQUIRED = "organization.create_instance_admin_required"
    ORGANIZATION_CREATE_LICENSE_REQUIRED = "organization.create_license_required"
    ORGANIZATION_NAME_REQUIRED = "organization.name_required"
    ORGANIZATION_NAME_TOO_LONG = "organization.name_too_long"
    ORGANIZATION_NAME_TAKEN = "organization.name_taken"
    ORGANIZATION_SIGNUP_DOMAINS_INSTANCE_ADMIN_REQUIRED = "organization.signup_domains_instance_admin_required"
    ORGANIZATION_SIGNUP_DOMAIN_CLAIMED = "organization.signup_domain_claimed"
    ORGANIZATION_MEMBER_INSTANCE_ADMIN = "organization.member_instance_admin"
    ORGANIZATION_NOTIFY_DOMAIN_INVALID = "organization.notify_domain_invalid"
    ORGANIZATION_NOTIFY_DOMAINS_REQUIRED = "organization.notify_domains_required"

    # User memory
    MEMORY_DISABLED = "memory.disabled"
    MEMORY_NOT_FOUND = "memory.not_found"
    MEMORY_TEXT_REQUIRED = "memory.text_required"
    MEMORY_TEXT_TOO_LONG = "memory.text_too_long"
    MEMORY_TOO_MANY_TAGS = "memory.too_many_tags"
    MEMORY_TAGS_REQUIRED = "memory.tags_required"
    MEMORY_INVALID_DATE = "memory.invalid_date"
    MEMORY_SENSITIVE = "memory.sensitive"
    MEMORY_LOOKS_LIKE_RULE = "memory.looks_like_rule"
    MEMORY_FULL = "memory.full"
    MEMORY_NOT_ACTIVE = "memory.not_active"

    # Evals
    # A suite run found no active cases. Suite runs skip drafts and archived
    # cases by design; ``drafts`` says how many drafts are waiting to be
    # activated so the user isn't told an obviously non-empty suite is empty.
    TEST_SUITE_NO_ACTIVE_CASES = "test_suite.no_active_cases"
    # Every case of the suite belongs to an agent the caller can't run evals for.
    TEST_SUITE_NO_RUNNABLE_CASES = "test_suite.no_runnable_cases"
    # The person starting the run has no credentials for an agent it queries.
    TEST_RUN_SIGN_IN_REQUIRED = "test_run.sign_in_required"
    TEST_CASE_FILE_MISSING = "test_case.file_missing"
    TEST_CASE_ARCHIVED = "test_case.archived"
    TEST_CASE_PROMPT_REQUIRED = "test_case.prompt_required"
    # A rule, model, agent or file that can't be used; ``reason`` says which.
    TEST_CASE_INVALID = "test_case.invalid"
    TEST_SUITE_NAME_REQUIRED = "test_suite.name_required"
    # The suite belongs to an agent the caller can't manage evals for.
    TEST_SUITE_NOT_YOURS = "test_suite.not_yours"

    # Conflicts
    RESOURCE_CONFLICT = "resource.conflict"
    DUPLICATE_RESOURCE = "resource.duplicate"
    # A review resolve named a main build/version that has since moved. Distinct
    # from RESOURCE_CONFLICT (which the resolve routes also raise for a selection
    # that no refresh can fix) so the client can retry ONLY the stale-main case.
    REVIEW_STALE_MAIN = "review.stale_main"

    # Settings
    SETTING_UPDATE_FAILED = "setting.update_failed"

    # LLM configuration
    LLM_MODEL_ID_REQUIRED = "llm.model_id_required"
    LLM_MODEL_ID_NOT_EDITABLE = "llm.model_id_not_editable"
    LLM_MODEL_ID_DUPLICATE = "llm.model_id_duplicate"
    LLM_MODEL_IS_GROUP_DEFAULT = "llm.model_is_group_default"
    LLM_GROUP_DEFAULT_INVALID = "llm.group_default_invalid"
    LLM_GROUP_DEFAULT_NOT_AVAILABLE = "llm.group_default_not_available"
    LLM_GROUP_DEFAULT_PRIORITY_ADMIN_ONLY = "llm.group_default_priority_admin_only"
    LLM_PROVIDER_HOLDS_DEFAULT = "llm.provider_holds_default"
    LLM_PROVIDER_MANAGER_ADMIN_ONLY = "llm.provider_manager_admin_only"
    LLM_PROVIDER_MANAGER_NOT_MEMBER = "llm.provider_manager_not_member"
    LLM_PROVIDER_KEY_REQUIRED_FOR_NEW_DESTINATION = "llm.provider_key_required_for_new_destination"
    LLM_PROVIDER_HOST_IDENTITY_ADMIN_ONLY = "llm.provider_host_identity_admin_only"
    LLM_LITELLM_UNAUTHORIZED = "llm.litellm_unauthorized"
    LLM_LITELLM_UNREACHABLE = "llm.litellm_unreachable"
    LLM_LITELLM_BAD_RESPONSE = "llm.litellm_bad_response"
    LLM_LITELLM_MODEL_STILL_ON_PROXY = "llm.litellm_model_still_on_proxy"
    LLM_LITELLM_NOT_A_LITELLM_PROVIDER = "llm.litellm_not_a_litellm_provider"
    LLM_LITELLM_SYNC_FAILED = "llm.litellm_sync_failed"

    # Member attributes
    MEMBER_ATTRIBUTES_INVALID = "member_attributes.invalid"
    # Per-member connection identity (member_mapped auth)
    MEMBER_IDENTITY_INVALID = "member_identity.invalid"
    MEMBER_IDENTITY_NOT_CONFIGURED = "member_identity.not_configured"
    MEMBER_IDENTITY_UNRESOLVED = "member_identity.unresolved"
    MEMBER_IDENTITY_EMAIL_UNVERIFIED = "member_identity.email_unverified"
    MEMBER_IDENTITY_TEST_EMAIL_INVALID = "member_identity.test_email_invalid"

    # Data execution
    QUERY_TIMEOUT = "query.timeout"
    QUERY_FAILED_SILENTLY = "query.failed_silently"
    # A run the user stopped (POST /api/query-runs/{id}/stop)
    QUERY_RUN_STOPPED = "query.run_stopped"
    QUERY_RUN_INVALID_ID = "query.run_invalid_id"

    # Remote shell permissions
    TOOL_OFF_ON_CONNECTION = "tool.off_on_connection"
    SHELL_RULES_TOOL_REQUIRED = "shell_rules.tool_required"
    SHELL_RULES_INVALID = "shell_rules.invalid"
    SHELL_CONFIRMATION_INVALID_SCOPE = "shell_confirmation.invalid_scope"
    SHELL_CONFIRMATION_REPORT_REQUIRED = "shell_confirmation.report_required"
    SHELL_CONFIRMATION_RULE_MISMATCH = "shell_confirmation.rule_mismatch"

    # Tool permission mode (Ask / Auto / Allow all)
    TOOL_PERMISSION_MODE_ALLOW_ALL_OFF = "tool_permission_mode.allow_all_off"
    TOOL_PERMISSION_MODE_ALLOW_ALL_DEFAULT_NEEDS_SWITCH = "tool_permission_mode.allow_all_default_needs_switch"
    TOOL_PERMISSION_MODE_JUDGE_MODEL_UNAVAILABLE = "tool_permission_mode.judge_model_unavailable"

    SSH_KEY_DISCOVERY_FAILED = "ssh.key_discovery_failed"

    # Sites allowed to frame BOW (Settings → General)
    FRAME_ANCESTORS_INVALID = "frame_ancestors.invalid"
    FRAME_ANCESTORS_TOO_MANY = "frame_ancestors.too_many"

    # Organization branding (Settings → Branding)
    THEME_COLOR_INVALID = "theme.color_invalid"
    THEME_BACKGROUND_NEEDS_DARK = "theme.background_needs_dark"
    THEME_BACKGROUND_TOO_LIGHT = "theme.background_too_light"
    THEME_IMAGE_UNSUPPORTED = "theme.image_unsupported"
    THEME_IMAGE_TOO_LARGE = "theme.image_too_large"
    THEME_IMAGE_INVALID = "theme.image_invalid"

    # Connections
    CONNECTION_CONFIG_INVALID = "connection.config_invalid"
    # Custom API: import tools from an OpenAPI / Swagger spec
    OPENAPI_IMPORT_INVALID = "connection.openapi_invalid"
    OPENAPI_IMPORT_FETCH_FAILED = "connection.openapi_fetch_failed"
    OPENAPI_IMPORT_TOO_LARGE = "connection.openapi_too_large"
    CONNECTION_ATHENA_MODE_SWITCH = "connection.athena_mode_switch"
    SLACK_CHANNELS_NOT_SLACK = "connection.slack_channels_not_slack"
    SLACK_CHANNELS_TOO_MANY = "connection.slack_channels_too_many"
    SLACK_CHANNELS_NOT_IDS = "connection.slack_channels_not_ids"
    SLACK_CHANNELS_UNAVAILABLE = "connection.slack_channels_unavailable"
    NEW_TABLES_UNSUPPORTED = "data_source.new_tables_unsupported"
    NEW_TABLES_PATTERNS_INVALID = "data_source.new_tables_patterns_invalid"

    # Watches (app/services/watch_service.py)
    WATCH_NOT_FOUND = "watch.not_found"
    WATCH_DISABLED = "watch.disabled"
    WATCH_LIMIT = "watch.limit"
    WATCH_INTERVAL_MIN = "watch.interval_min"
    WATCH_SCHEDULE_INVALID = "watch.schedule_invalid"
    WATCH_PROMPT_MISSING = "watch.prompt_missing"
    WATCH_AGENTS_INVALID = "watch.agents_invalid"
    WATCH_QUERY_WITHHELD = "watch.query_withheld"
    WATCH_QUERY_FILES = "watch.query_files"
    WATCH_QUERY_STEPS = "watch.query_steps"
    WATCH_NO_ACCESS = "watch.no_access"
    WATCH_SHARED_EDIT = "watch.shared_edit"
    WATCH_SHARED_FULL = "watch.shared_full"
    WATCH_ADMIN_SHARES = "watch.admin_shares"
    WATCH_NOT_TRIPPED = "watch.not_tripped"
    WATCH_PROMPT_STARTED = "watch.prompt_started"
    WATCH_TRIP_OVER = "watch.trip_over"
    WATCH_REPORT_INVALID = "watch.report_invalid"
    WATCH_BUSY = "watch.busy"
