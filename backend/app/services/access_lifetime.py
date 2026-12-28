"""How long each kind of sign-in lasts, as the organization configured it.

One place for the organization settings that bound access by time (edited on
Admin > Security). Every default is what the product did before the settings
existed, so an organization that never opens the page sees no change:

- ``session_lifetime_hours``: the web session. 168 (7 days) by default and at
  most: the browser keeps the session cookie for 7 days, so a longer token
  could not be used anyway. Applies from the person's next sign-in.
- ``<channel>_reverify_days``: how often a person linked on a chat channel
  must prove who they are again. 0 = never.
- ``api_key_max_lifetime_days``: the longest a new personal API key may live.
  0 = no limit. Keys that already exist keep their expiry.
- ``mcp_token_lifetime_days``: how long an MCP / OAuth connection lasts before
  the person connects again. 0 = the 365 days that restart on every refresh.

Removal and deactivation are not time limits and are not decided here: every
credential re-checks the account on each use.
"""
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization_settings import OrganizationSettings

SESSION_LIFETIME_HOURS = "session_lifetime_hours"
API_KEY_MAX_LIFETIME_DAYS = "api_key_max_lifetime_days"
MCP_TOKEN_LIFETIME_DAYS = "mcp_token_lifetime_days"

# Channels whose linked people can be asked to verify again.
REVERIFY_CHANNELS = ("whatsapp", "email", "slack", "teams", "google_chat")

MAX_SESSION_HOURS = 24 * 7

# key -> (lowest, highest) whole number an admin may store.
BOUNDS = {
    SESSION_LIFETIME_HOURS: (1, MAX_SESSION_HOURS),
    API_KEY_MAX_LIFETIME_DAYS: (0, 3650),
    MCP_TOKEN_LIFETIME_DAYS: (0, 365),
    **{f"{channel}_reverify_days": (0, 365) for channel in REVERIFY_CHANNELS},
}

DEFAULTS = {key: 0 for key in BOUNDS}
DEFAULTS[SESSION_LIFETIME_HOURS] = MAX_SESSION_HOURS


def reverify_key(platform_type: str) -> Optional[str]:
    key = f"{platform_type}_reverify_days"
    return key if key in BOUNDS else None


def validate(key: str, value) -> int:
    """The value to store for ``key``, or ValueError naming the allowed range."""
    low, high = BOUNDS[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be a whole number from {low} to {high}.")
    return value


def _read(config: Optional[dict], key: str) -> int:
    value = (config or {}).get(key)
    if isinstance(value, dict):  # tolerate {'value': N} storage
        value = value.get("value")
    try:
        return validate(key, value)
    except ValueError:
        return DEFAULTS[key]


async def org_lifetime(db: AsyncSession, organization_id, key: str) -> int:
    """The organization's stored value for ``key``, or its default."""
    config = (await db.execute(
        select(OrganizationSettings.config).where(
            OrganizationSettings.organization_id == str(organization_id)
        )
    )).scalars().first()
    return _read(config, key)


async def session_lifetime_seconds(db: AsyncSession, user_id) -> int:
    """How long a new web session of this user lasts: the shortest lifetime
    among the organizations they belong to (a session reaches all of them)."""
    from app.models.membership import Membership

    configs = (await db.execute(
        select(OrganizationSettings.config)
        .join(Membership, Membership.organization_id == OrganizationSettings.organization_id)
        .where(Membership.user_id == str(user_id), Membership.deleted_at.is_(None))
    )).scalars().all()
    hours = min((_read(config, SESSION_LIFETIME_HOURS) for config in configs), default=MAX_SESSION_HOURS)
    return hours * 3600


async def reverification_due(db: AsyncSession, mapping, now: Optional[datetime] = None) -> bool:
    """Whether a verified chat link is older than its channel allows."""
    key = reverify_key(mapping.platform_type)
    if key is None:
        return False
    days = await org_lifetime(db, mapping.organization_id, key)
    if days <= 0:
        return False
    # A link verified before the timestamp existed counts from its creation.
    since = mapping.last_verified_at or mapping.created_at
    if since is None:
        return True
    return (now or datetime.utcnow()) - since >= timedelta(days=days)


async def api_key_max_lifetime(db: AsyncSession, organization_id) -> Optional[timedelta]:
    days = await org_lifetime(db, organization_id, API_KEY_MAX_LIFETIME_DAYS)
    return timedelta(days=days) if days > 0 else None


async def mcp_token_lifetime(db: AsyncSession, organization_id) -> Optional[timedelta]:
    """The fixed lifetime of an MCP connection, or None for the default."""
    days = await org_lifetime(db, organization_id, MCP_TOKEN_LIFETIME_DAYS)
    return timedelta(days=days) if days > 0 else None
