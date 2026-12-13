"""Enterprise-Managed Authorization: the ID-JAG JWT bearer grant.

An MCP client (Claude) presents an Identity Assertion JWT Authorization Grant
(ID-JAG, draft-ietf-oauth-identity-assertion-authz-grant) at the token endpoint
with ``grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer``. BOW trusts the
assertion only when the OAuth application it is redeemed for has enabled
enterprise-managed access and lists the assertion's exact issuer:

- ``oidc_provider``: the organization's own identity provider (for example
  Okta Cross App Access), named by an enabled ``oidc_providers`` entry. The
  issuer and signing keys come from that operator-configured provider, and the
  person is found by the same SSO binding the provider's sign-in creates
  (``oauth_accounts``), with an optional email fallback limited to listed
  domains.
- ``claude``: a Claude organization's own issuer
  (``https://identity.anthropic.com/issuers/<id>``). Claude checks only Claude
  organization membership, so the person is found by email, and only for the
  email domains the admin listed.

Either way the person must already be an active member of the application's
organization: nobody is created here. Assertions are single use (``jti``), the
issued token is short-lived, scoped to the MCP surface and has no refresh token.
"""

import hashlib
import logging
import os
import secrets
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import httpx
import jwt
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.models.oauth_account import OAuthAccount
from app.models.oauth_server import OAuthAccessToken, OAuthClient, OAuthIdJagReplay
from app.models.user import User
from app.settings.config import settings

logger = logging.getLogger(__name__)

GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
GRANT_PROFILE = "urn:ietf:params:oauth:grant-profile:id-jag"
JWT_TYPE = "oauth-id-jag+jwt"
ALGORITHMS = ("RS256", "ES256")
CLOCK_SKEW = 60
TOKEN_LIFETIME = 3600
MAX_ISSUERS = 10
MAX_DOMAINS = 50
ISSUER_TYPES = ("oidc_provider", "claude")
# Anthropic signs Claude-issued assertions under this prefix, one issuer per
# Claude organization. The override exists for local simulations only.
CLAUDE_ISSUER_PREFIX = os.environ.get(
    "BOW_ID_JAG_CLAUDE_ISSUER_PREFIX", "https://identity.anthropic.com/issuers/"
)
_CACHE: dict = {}


class GrantError(Exception):
    def __init__(self, error, description, status=400):
        super().__init__(description)
        self.error, self.description, self.status = error, description, status


# ── Configuration ──────────────────────────────────────────────────────


def _provider(name):
    return next(
        (p for p in settings.bow_config.oidc_providers if p.name == name and p.enabled),
        None,
    )


def _domains(value, *, required):
    if value is None:
        value = []
    if not isinstance(value, list) or len(value) > MAX_DOMAINS:
        raise ValueError("email_domains must be a list")
    domains = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("email_domains must be a list of domains")
        domain = item.strip().lower().lstrip("@")
        labels = domain.split(".")
        if (
            len(labels) < 2
            or len(domain) > 253
            or any(not label or len(label) > 63 or not label.replace("-", "").isalnum() for label in labels)
        ):
            raise ValueError(f"Invalid email domain: {item}")
        if domain not in domains:
            domains.append(domain)
    if required and not domains:
        raise ValueError("List at least one email domain")
    return domains


def _claude_issuer(value):
    issuer = (value or "").strip() if isinstance(value, str) else ""
    rest = issuer[len(CLAUDE_ISSUER_PREFIX):] if issuer.startswith(CLAUDE_ISSUER_PREFIX) else ""
    if not rest or "/" in rest or "?" in rest or "#" in rest or len(issuer) > 512:
        raise ValueError(f"A Claude issuer looks like {CLAUDE_ISSUER_PREFIX}<issuer-id>")
    return issuer


def provider_options():
    return [
        {"name": p.name, "label": p.label or p.name, "issuer": p.issuer}
        for p in settings.bow_config.oidc_providers
        if p.enabled and p.issuer
    ]


def validate_settings(value):
    """Normalize an application's ``id_jag`` setting; None disables it."""
    if value is None or value == {}:
        return None
    if not isinstance(value, dict) or set(value) != {"issuers"}:
        raise ValueError("Specify issuers")
    raw = value["issuers"]
    if not isinstance(raw, list) or not raw or len(raw) > MAX_ISSUERS:
        raise ValueError("List at least one trusted issuer")
    issuers, seen = [], set()
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("type") not in ISSUER_TYPES:
            raise ValueError("Each issuer needs a type of oidc_provider or claude")
        if entry["type"] == "oidc_provider":
            if set(entry) - {"type", "provider", "email_domains"}:
                raise ValueError("Unknown issuer field")
            cfg = _provider(entry.get("provider"))
            if cfg is None or not cfg.issuer:
                raise ValueError("Select an enabled sign-in provider")
            normalized = {
                "type": "oidc_provider",
                "provider": cfg.name,
                "issuer": cfg.issuer,
                "email_domains": _domains(entry.get("email_domains"), required=False),
            }
        else:
            if set(entry) - {"type", "issuer", "email_domains"}:
                raise ValueError("Unknown issuer field")
            normalized = {
                "type": "claude",
                "issuer": _claude_issuer(entry.get("issuer")),
                "email_domains": _domains(entry.get("email_domains"), required=True),
            }
        if normalized["issuer"] in seen:
            raise ValueError("Each issuer can be listed once")
        seen.add(normalized["issuer"])
        issuers.append(normalized)
    return {"issuers": issuers}


def live_issuer(config, issuer):
    """The trusted issuer entry for ``issuer``, or None when it no longer applies.

    An ``oidc_provider`` entry stops applying when the operator disables the
    provider or changes its issuer, so tokens and grants follow the live
    configuration rather than a snapshot.
    """
    for entry in (config or {}).get("issuers") or []:
        if entry.get("issuer") != issuer:
            continue
        if entry.get("type") == "oidc_provider":
            cfg = _provider(entry.get("provider"))
            if cfg is None or cfg.issuer != issuer:
                return None
        return entry
    return None


def token_context_valid(context, client):
    """Re-check an issued ID-JAG token against the application's live setting."""
    marker = (context or {}).get("id_jag") or {}
    entry = live_issuer(client.id_jag, marker.get("issuer"))
    return entry is not None and entry == marker.get("entry")


# ── Assertion validation ───────────────────────────────────────────────


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port


async def _json(url, refresh=False):
    cached = _CACHE.get(url)
    if not refresh and cached and cached[0] > time.monotonic():
        return cached[1]
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        response = await client.get(url)
        response.raise_for_status()
        value = response.json()
    if not isinstance(value, dict):
        raise ValueError("Invalid metadata document")
    if len(_CACHE) >= 128:
        _CACHE.clear()
    _CACHE[url] = (time.monotonic() + 300, value)
    return value


async def _signing_key(issuer, kid):
    """Find ``kid`` in the issuer's published keys.

    The discovery document is fetched from the configured issuer itself and
    must name that issuer; its ``jwks_uri`` must be https or on the issuer's
    own origin. Nothing in the presented token chooses a URL.
    """
    metadata = await _json(f"{issuer.rstrip('/')}/.well-known/openid-configuration")
    if metadata.get("issuer") != issuer:
        raise ValueError("Issuer discovery mismatch")
    jwks_uri = metadata.get("jwks_uri")
    if not isinstance(jwks_uri, str):
        raise ValueError("Issuer publishes no keys")
    if urlsplit(jwks_uri).scheme != "https" and _origin(jwks_uri) != _origin(issuer):
        raise ValueError("Issuer keys must be served over https")
    for refresh in (False, True):
        keys = await _json(jwks_uri, refresh=refresh)
        key = next((k for k in keys.get("keys", []) if isinstance(k, dict) and k.get("kid") == kid), None)
        if key:
            return key
    raise ValueError("Unknown signing key")


def _normalize_resource(value):
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        return None
    port = parts.port
    host = parts.hostname.lower()
    if port and not ((parts.scheme == "https" and port == 443) or (parts.scheme == "http" and port == 80)):
        host = f"{host}:{port}"
    return urlunsplit((parts.scheme.lower(), host, parts.path.rstrip("/"), "", ""))


def resource_matches(value, published):
    normalized = _normalize_resource(value) if isinstance(value, str) else None
    return normalized is not None and normalized == _normalize_resource(published)


async def verify_assertion(assertion, *, client, as_issuer, mcp_resource):
    """Validate an ID-JAG for ``client``; return (claims, trusted issuer entry)."""
    if not isinstance(assertion, str) or len(assertion) > 16384:
        raise GrantError("invalid_grant", "Invalid identity assertion")
    try:
        header = jwt.get_unverified_header(assertion)
        unverified = jwt.decode(assertion, options={"verify_signature": False})
    except jwt.PyJWTError:
        raise GrantError("invalid_grant", "Invalid identity assertion") from None
    if str(header.get("typ", "")).lower() != JWT_TYPE:
        raise GrantError("invalid_grant", "The assertion is not an ID-JAG")
    if header.get("alg") not in ALGORITHMS or not isinstance(header.get("kid"), str):
        raise GrantError("invalid_grant", "Unsupported assertion signature")
    issuer = unverified.get("iss")
    entry = live_issuer(client.id_jag, issuer) if isinstance(issuer, str) else None
    if entry is None:
        raise GrantError("invalid_grant", "The assertion issuer is not trusted for this application")
    try:
        key = await _signing_key(issuer, header["kid"])
        if key.get("alg") and key["alg"] != header["alg"]:
            raise ValueError("Key algorithm mismatch")
        claims = jwt.decode(
            assertion,
            jwt.PyJWK.from_dict(key, algorithm=header["alg"]).key,
            algorithms=[header["alg"]],
            issuer=issuer,
            leeway=CLOCK_SKEW,
            options={
                "require": ["iss", "sub", "aud", "client_id", "jti", "exp", "iat"],
                "verify_aud": False,
            },
        )
    except httpx.HTTPError:
        raise GrantError("temporarily_unavailable", "The issuer's keys are unavailable; retry", 503) from None
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        raise GrantError("invalid_grant", "Invalid identity assertion") from None

    aud = claims["aud"]
    if isinstance(aud, list):
        aud = aud[0] if len(aud) == 1 else None
    if aud != as_issuer:
        raise GrantError("invalid_grant", "The assertion is for another authorization server")
    if claims["client_id"] != client.client_id:
        raise GrantError("invalid_grant", "The assertion was issued to another client")
    if claims["iat"] > time.time() + CLOCK_SKEW:
        raise GrantError("invalid_grant", "The assertion is not valid yet")
    if not isinstance(claims["sub"], str) or not claims["sub"] or not isinstance(claims["jti"], str) or not claims["jti"]:
        raise GrantError("invalid_grant", "Invalid identity assertion")
    if "resource" in claims:
        values = claims["resource"] if isinstance(claims["resource"], list) else [claims["resource"]]
        if not values or not all(resource_matches(v, mcp_resource) for v in values):
            raise GrantError("invalid_grant", "The assertion is for another resource")
    return claims, entry


async def _consume_jti(db, issuer, jti, exp):
    now = datetime.utcnow()
    await db.execute(delete(OAuthIdJagReplay).where(OAuthIdJagReplay.expires_at < now))
    key = hashlib.sha256(f"{issuer}\n{jti}".encode()).hexdigest()
    db.add(
        OAuthIdJagReplay(
            key_hash=key,
            expires_at=datetime.utcfromtimestamp(exp) + timedelta(seconds=CLOCK_SKEW),
        )
    )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise GrantError("invalid_grant", "The assertion was already used") from None


def _email_domain(email):
    return email.rsplit("@", 1)[1].lower() if isinstance(email, str) and email.count("@") == 1 else None


async def _user_by_email(db, email, domains):
    if not domains or _email_domain(email) not in domains:
        return None
    rows = (
        await db.execute(select(User.id).where(func.lower(User.email) == email.strip().lower()))
    ).scalars().all()
    return rows[0] if len(rows) == 1 else None


def _provider_subject(claims, entry):
    """The account id SSO sign-in stored for this person, or None.

    Sign-in stores the provider's ``uid_claim`` (``sub`` by default; ``oid``
    for some Entra setups). The assertion is matched on the same claim. An
    assertion without it cannot be matched on ``sub`` instead: the stored ids
    are values of the other claim, so only the email fallback can apply.
    """
    cfg = _provider(entry["provider"])
    uid_claim = (getattr(cfg, "uid_claim", None) or "sub") if cfg else "sub"
    value = claims.get(uid_claim)
    if value is None or isinstance(value, (dict, list, bool)) or str(value) == "":
        if uid_claim != "sub":
            logger.info(
                "ID-JAG assertion has no %s claim, the account id provider %s stores",
                uid_claim, entry["provider"],
            )
        return None
    return str(value)


async def resolve_user(db, claims, entry):
    """The BOW user an assertion names, or None."""
    if entry["type"] == "oidc_provider":
        subject = _provider_subject(claims, entry)
        account = subject and (
            await db.execute(
                select(OAuthAccount.user_id).where(
                    OAuthAccount.oauth_name == entry["provider"],
                    OAuthAccount.account_id == subject,
                )
            )
        ).scalars().first()
        if account:
            return str(account)
    return await _user_by_email(db, claims.get("email"), entry.get("email_domains") or [])


# ── Grant ──────────────────────────────────────────────────────────────


async def redeem(db, service, *, client_id, client_secret, assertion, scope, resource, as_issuer, mcp_resource):
    if not client_secret:
        raise GrantError("invalid_client", "Client authentication is required", 401)
    client = await service.validate_client(db, client_id, client_secret)
    if client is None:
        raise GrantError("invalid_client", "Invalid client credentials", 401)
    if not client.id_jag:
        raise GrantError("unauthorized_client", "Enterprise-managed access is not enabled for this application")
    if resource is not None and not resource_matches(resource, mcp_resource):
        raise GrantError("invalid_target", "Unknown resource")
    if "mcp" not in (client.scopes or "").split():
        raise GrantError("invalid_scope", "This application has no MCP access")
    # The ID-JAG grant opens the MCP surface only. A client's own scope names
    # (the assertion's or the request's) are informational for this server.
    granted = "mcp"

    claims, entry = await verify_assertion(
        assertion, client=client, as_issuer=as_issuer, mcp_resource=mcp_resource
    )
    await _consume_jti(db, claims["iss"], claims["jti"], claims["exp"])

    user_id = await resolve_user(db, claims, entry)
    if not user_id or not await service._active_subject(db, user_id, client.organization_id):
        await db.commit()  # keep the jti spent
        logger.info("ID-JAG denied: client_id=%s issuer_type=%s", client_id, entry["type"])
        raise GrantError("access_denied", "This person has no access to this Bag of Words organization")

    from app.services.oauth_server_service import ACCESS_TOKEN_PREFIX, _generate_token, _hash

    # Recheck the application after the remote key fetch: a concurrent disable,
    # secret rotation or issuer removal wins over this grant.
    fresh = await db.scalar(
        select(OAuthClient)
        .where(OAuthClient.client_id == client_id)
        .execution_options(populate_existing=True)
    )
    if (
        not fresh
        or fresh.deleted_at
        or not fresh.enabled
        or live_issuer(fresh.id_jag, claims["iss"]) != entry
        or not secrets.compare_digest(_hash(client_secret), fresh.client_secret_hash)
    ):
        await db.commit()
        raise GrantError("invalid_grant", "Application access changed")

    token, token_hash = _generate_token(ACCESS_TOKEN_PREFIX)
    db.add(
        OAuthAccessToken(
            token_hash=token_hash,
            client_id=client_id,
            user_id=user_id,
            organization_id=fresh.organization_id,
            scope=granted,
            expires_at=datetime.utcnow() + timedelta(seconds=TOKEN_LIFETIME),
            exchange_context={"id_jag": {"issuer": claims["iss"], "entry": entry}},
        )
    )
    await db.commit()
    logger.info("ID-JAG redeemed: client_id=%s issuer_type=%s", client_id, entry["type"])
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": TOKEN_LIFETIME,
        "scope": granted,
    }
