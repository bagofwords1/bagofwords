"""
Central registry of all permission strings used in the application.

This is the single source of truth for valid permissions. Route decorators
reference these strings, the frontend receives them via whoami, and the
RolesManager UI groups them by category for the role editor.

Some permissions are HIDDEN from the role editor UI and granted to every org
member instead — see BASELINE_PERMISSIONS below. Reports are hidden because
view/create are baseline product usage and update/delete/publish are gated by
ownership in the route layer (see `owner_only=True` on the report routes), so
a checkbox for them would be meaningless. Files are hidden for the same
reason: attaching a file to a chat and reading it back is what an ordinary
member does, not an admin privilege.

Connection view is derived from data_source access; connection write is
gated by the org-level `manage_connections` permission or a per-connection
`manage_connection` grant. A member with `create_connections` may create
connections; creating one grants them ownership of it
(`grant_connection_owner`: manage it and every agent on it).
"""

# ── Org-level Permission Categories (visible in UI) ──────────────────────
# Used by the frontend RolesManager to group checkboxes.

PERMISSION_CATEGORIES = {
    # Using the BOW workspace itself (home, reports, agents, settings pages
    # and the API behind them). A member whose roles do not carry it is an
    # *app user*: they can open the published artifacts shared with them (at
    # /d/{ref}, embedded in a host application, or from the /apps launcher)
    # and nothing else. Granted to `member` by default and backfilled onto
    # every existing role (migration appuser01), so withholding it is the
    # admin's deliberate act: the seeded `app_user` system role is the role
    # without it. See core/workspace_access.py for the gate.
    #
    # `access_api` lets an app user use BOW programmatically -- with a personal
    # API key, from an application they sign in to with BOW (OAuth), or from an
    # MCP client -- as a workspace member would, while the
    # browser still shows them only their apps. A request carrying such a
    # credential counts as workspace access for a holder of `access_api` (see
    # permission_resolver.has_workspace_access); a browser session never does.
    # On by default in the built-in `app_user` role (DEFAULT_APP_USER_PERMISSIONS,
    # migration appuserapi01); an admin turns it off by editing that role.
    "Workspace": [
        "access_workspace",
        "access_api",
    ],
    "Data & Connections": [
        "create_data_source",
        "create_connections",
        "manage_connections",
    ],
    "Instructions": [
        "manage_instructions",
    ],
    "Entities": [
        "manage_entities",
    ],
    "Evals": [
        "manage_evals",
    ],
    # Generated code (SQL/Python) produced by the agent. `view_code` gates
    # SEEING it anywhere it is rendered; `run_custom_code` gates editing and
    # executing caller-supplied code and implies `view_code` (see
    # permission_resolver.ORG_PERM_IMPLIES_ORG). Both are granted to `member`
    # by default, so withholding them is the admin's deliberate act.
    "Code": [
        "view_code",
        "run_custom_code",
        # This user's agent is offered the agent-sandbox tools (create_sandbox /
        # run_in_sandbox / ...). Deliberately NOT in DEFAULT_ON_PERMISSIONS: an
        # admin adds it to the roles that should have it.
        "use_agent_sandbox",
    ],
    "Members": [
        "manage_members",
        "manage_service_accounts",
    ],
    "Settings": [
        "manage_settings",
        "manage_llm",
        # Sandbox computes, environments, settings and the fleet view
        # (Settings → Sandbox). Separate from `manage_settings` on purpose:
        # whoever holds it is effectively root on the sandbox hosts.
        "manage_sandboxes",
    ],
    # Sharing a dashboard beyond named people: with the whole organization
    # ('internal') or with anyone who has the link ('public'). Sharing with
    # chosen people and groups, and publishing, stay open to every member
    # (publish_reports is baseline). Granted to `member` by default and
    # backfilled onto every existing role (migration shareorg01), so taking it
    # off a role is the admin's deliberate act. Enforced in
    # services/org_sharing_policy.py.
    "Dashboards": [
        "share_to_organization",
    ],
    # Broadcasts: one message sent to many people, each optionally with their
    # own data (docs/design/broadcasts-plan.md). All off by default: an admin
    # grants them to the data people who should reach the org at scale.
    # create = define and sample; send = approve a run (implies create);
    # manage = see, pause and take over every broadcast in the org.
    "Broadcasts": [
        "create_broadcasts",
        "send_broadcasts",
        "manage_broadcasts",
    ],
    # Harnesses: named sets of AI-setting overrides for agent runs
    # (app/models/harness.py). Off by default. create = make harnesses and
    # manage the ones you made; manage = edit every harness in the
    # organization and choose the default one (implies create).
    "Harnesses": [
        "create_harnesses",
        "manage_harnesses",
    ],
    # Secrets: passwords and API keys the agent may use (app/models/secret.py).
    # Off by default. create = make organization secrets, share them and
    # manage the ones you made; manage = edit and share every organization
    # secret (implies create). Neither reads a value: nothing does. Personal
    # secrets need no permission: every member keeps their own.
    "Secrets": [
        "create_secrets",
        "manage_secrets",
    ],
    "Enterprise": [
        "view_audit_logs",
        "manage_identity_providers",
    ],
}

# Hidden categories: registered as valid permission strings (route decorators
# still reference them) and granted to every org member via
# BASELINE_PERMISSIONS, but excluded from the /permissions/registry response so
# they don't appear in the role editor.
HIDDEN_PERMISSION_CATEGORIES = {
    "Reports": [
        "view_reports",
        "create_reports",
        "update_reports",
        "delete_reports",
        "publish_reports",
    ],
    # view_members is baseline for any authenticated org member.
    "Members": [
        "view_members",
    ],
    # Uploading a file to a chat, listing files to @-mention one, and reading
    # file content back (which is also how images render in a conversation).
    "Files": [
        "manage_files",
    ],
}

# Flatten to get all valid permission strings (excludes the full_admin_access wildcard)
ALL_PERMISSIONS = set()
for perms in PERMISSION_CATEGORIES.values():
    ALL_PERMISSIONS.update(perms)
for perms in HIDDEN_PERMISSION_CATEGORIES.values():
    ALL_PERMISSIONS.update(perms)

# ── Baseline permissions ─────────────────────────────────────────────────
# Granted by the resolver to every human member of an organization, on top of
# whatever their roles carry (see ``_resolve_permissions_inner``).
#
# Hidden ⇒ baseline, and the two sets are deliberately the same set. That
# equivalence is what makes hiding a permission safe: a hidden permission is
# absent from the role editor, so the editor cannot grant it — if it were not
# baseline it would be reachable only through the seeded `member` role, and any
# custom role would silently produce a user who cannot open a report or attach
# a file to a chat.
#
# To make a permission withholdable, move it out of
# HIDDEN_PERMISSION_CATEGORIES into PERMISSION_CATEGORIES so a role can
# actually grant it. Do not add a permission to one of these without the other.
#
# Service accounts are excluded (they have no Membership row): an API key holds
# exactly what its role grants. New service accounts default to the `member`
# role, which is seeded with this same set.
BASELINE_PERMISSIONS = sorted(
    p for perms in HIDDEN_PERMISSION_CATEGORIES.values() for p in perms
)

# ── Resource Permission Options ──────────────────────────────────────────
# Available permission strings for resource_grants by resource type.
#
# `connection` grants let an admin delegate, per connection:
#   - manage_connection    → edit config / test / reindex / delete the connection
#   - create_data_sources  → create agents on this connection
#   - manage_data_sources  → manage ALL agents on this connection (implies
#                            create_data_sources; cascades to per-agent `manage`)

RESOURCE_PERMISSIONS = {
    "folder": ["view", "manage", "manage_instructions", "manage_files", "manage_evals", "train_models", "manage_models"],
    "data_source": [
        "manage_instructions",
        "create_entities",
        "manage_evals",
        "train_models",
        "manage_models",
        "manage",
        "manage_members",
    ],
    "connection": [
        "manage_connection",
        "create_data_sources",
        "manage_data_sources",
    ],
    # Projects (shared report folders). `view` = see the project and read its
    # reports; `manage` = edit the project, its defaults and its members.
    # Granted per-user/group when a project is shared; not exposed in the
    # role editor (sharing UI manages these grants directly).
    "project": [
        "view",
        "manage",
    ],
    # `use` on a sandbox environment: create and run agent sandboxes from it.
    # An environment that carries secrets or internet access is limited to the
    # roles, groups or users granted it. Written only by
    # PUT /sandbox/environments/{id}/access.
    "sandbox_environment": ["use"],
    # `use` = pick this harness in the prompt box; `manage` = edit it and its
    # access (implies use). Written by PUT /harnesses/{id}/access and the
    # creator's own grant; not exposed in the role editor.
    "harness": ["use", "manage"],
    # `use` = the agent may use this organization secret in this person's
    # runs; `manage` = edit it, replace its value and change its access
    # (implies use). Written by PUT /secrets/{id}/access and the creator's
    # own grant; not exposed in the role editor.
    "secret": ["use", "manage"],
}

# ── Merged categories for the role editor UI ─────────────────────────────
# Groups related categories into fewer rows for a cleaner modal.

MERGED_CATEGORIES = {
    "Data & Knowledge": ["Data & Connections", "Instructions", "Entities", "Evals", "Code"],
    "Members & Access": ["Members"],
    "Broadcasts": ["Broadcasts"],
    "Settings & Admin": ["Settings", "Harnesses", "Secrets", "Enterprise"],
}

# Resource-scoped permission groups — shown per-resource in the role editor.
# Flat list (no Read/Full tiers) — the UI renders these as plain checkboxes.

RESOURCE_SCOPED_GROUPS = {
    "data_source": {
        "Permissions": [
            "manage_instructions",
            "create_entities",
            "manage_evals",
            "train_models",
            "manage_models",
            "manage",
            "manage_members",
        ],
    },
    "connection": {
        "Permissions": [
            "manage_connection",
            "create_data_sources",
            "manage_data_sources",
        ],
    },
}


# ── Default Role Permission Sets ─────────────────────────────────────────
# These define what the system-seeded admin and member roles contain.

# ── Default-on, withholdable permissions ─────────────────────────────────
# Granted to `member` (and backfilled onto every pre-existing role) so that
# adding them changed nobody's access, while an admin can now take them away.
#
# They are deliberately NOT baseline: a baseline permission is granted to every
# member by the resolver and so cannot be withheld by any role, which is exactly
# what this feature needs to be able to do. The cost of that choice is that they
# must be seeded and backfilled explicitly (see the alembic backfill migration),
# because a user whose only role is a custom one gets baseline and nothing else.
DEFAULT_ON_PERMISSIONS = [
    "access_workspace",
    "view_code",
    "run_custom_code",
    "share_to_organization",
]

# Member: the baseline set plus the default-on permissions. Seeded explicitly so
# the `member` role row is self-describing in the database (and so service
# accounts, which default to this role and get no baseline grant, still hold it).
#
# This is deliberately a strict SUPERSET of BASELINE_PERMISSIONS. The two were
# identical until code visibility became withholdable; keeping them equal would
# have forced `view_code` to be baseline, i.e. ungrantable-and-unwithholdable.
DEFAULT_MEMBER_PERMISSIONS = sorted(set(BASELINE_PERMISSIONS) | set(DEFAULT_ON_PERMISSIONS))

# The permission that separates a workspace member from an app user, and the
# system role that lacks it. Baseline permissions are only granted alongside
# it (see permission_resolver), so an app user holds exactly what their roles
# carry: by default, the API (``access_api``) and nothing in the browser.
WORKSPACE_ACCESS = "access_workspace"
# Workspace access through an API key or OAuth token only (see above).
API_ACCESS = "access_api"
APP_USER_ROLE = "app_user"
# Mirrors the global app_user system role row (seeded empty by appuser01,
# `access_api` added by appuserapi01).
DEFAULT_APP_USER_PERMISSIONS: list = [API_ACCESS]

# Admin: gets all org perms via full_admin_access wildcard.
DEFAULT_ADMIN_PERMISSIONS = ["full_admin_access"]
