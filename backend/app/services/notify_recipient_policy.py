"""Who the agent may notify outside the organization's own members.

By default ``notify`` (and the MCP ``send_email`` tool) only reaches members
and pending invites. An admin can additionally approve whole email domains —
colleagues who have no account here — via
``OrganizationSettings.config["notify_recipients"]``::

    {"enabled": true, "allowed_domains": ["acme.com"]}

Off by default. The match is on the exact domain (no subdomains, no wildcards),
so approving ``acme.com`` does not approve ``partners.acme.com``.

This module is the single reader of that setting and the single place an
outside address is validated; ``NotifyService.resolve_recipients`` is the only
caller that turns its answer into a delivery.
"""
from __future__ import annotations

from typing import Any, FrozenSet, Iterable, List, Optional

from sqlalchemy import select

CONFIG_KEY = "notify_recipients"

# One notify call reaches at most this many people besides the sender. Larger
# audiences are what broadcasts are for (approval, per-person drafts, pacing).
MAX_RECIPIENTS = 50


class InvalidDomain(ValueError):
    """A domain an admin typed that cannot be an email domain."""

    def __init__(self, raw: Any):
        super().__init__(f"Invalid domain: {raw!r}")
        self.raw = raw


def normalize_domains(domains: Optional[Iterable[Any]]) -> List[str]:
    """Lower-cased, trimmed, de-duplicated domains in the order given.

    Raises :class:`InvalidDomain` for anything that is not a plain domain: an
    address (``@``), a wildcard, whitespace, or a name without a dot.
    """
    out: List[str] = []
    seen: set[str] = set()
    for raw in domains or []:
        if not isinstance(raw, str):
            raise InvalidDomain(raw)
        d = raw.strip().lower()
        if not d:
            continue
        if "@" in d or "*" in d or any(ch.isspace() for ch in d):
            raise InvalidDomain(raw)
        if "." not in d or len(d) > 253:
            raise InvalidDomain(raw)
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def policy_from_config(config: Any) -> dict:
    """The stored policy as ``{"enabled": bool, "allowed_domains": [str]}``."""
    raw = config.get(CONFIG_KEY) if isinstance(config, dict) else None
    if not isinstance(raw, dict):
        raw = {}
    domains = [d.strip().lower() for d in (raw.get("allowed_domains") or []) if isinstance(d, str) and d.strip()]
    return {"enabled": bool(raw.get("enabled", False)), "allowed_domains": domains}


async def approved_domains(db, organization_id: str) -> FrozenSet[str]:
    """Domains this organization currently lets the agent notify (empty while
    the setting is off)."""
    from app.models.organization_settings import OrganizationSettings

    if db is None or not organization_id:
        return frozenset()
    row = (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization_id))
    )).scalars().first()
    policy = policy_from_config(getattr(row, "config", None))
    if not policy["enabled"]:
        return frozenset()
    return frozenset(policy["allowed_domains"])


def outside_address_domain(address: str) -> Optional[str]:
    """The domain of a well-formed address, or None.

    Member addresses are matched against rows we already hold; an outside
    address is free text from the model that ends up in SMTP headers, so it has
    to be a syntactically valid mailbox before its domain is even looked at.
    """
    from email_validator import EmailNotValidError, validate_email

    if not isinstance(address, str) or any(ch.isspace() or ord(ch) < 32 for ch in address):
        return None
    try:
        parsed = validate_email(address, check_deliverability=False)
    except EmailNotValidError:
        return None
    return (parsed.ascii_domain or parsed.domain or "").lower() or None
