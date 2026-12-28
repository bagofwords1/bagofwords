"""Per-member identity from the member's own BOW login ("member_email" auth).

Some sources give BOW one organization-wide secret that can sign *any* account
in, named by its email: the KMS Lighthouse hash login takes the tenant's "API
users" secret key and an email. A connection saved with such an auth variant
(``AuthVariant.member_identity == "email"``) has no shared identity at all, so
it is per-user by construction: every call runs as the person who makes it,
and that person is named by the email they log in to BOW with.

Nothing is stored for a member and nobody signs in. The rules, enforced here
once for every query path:

* the email is the BOW **login** email, which a member cannot change themselves
  (``UserManager.update`` refuses it; an administrator can), and only a
  verified one counts. The display name is never used: a member can edit it;
* a member whose email is not verified is BLOCKED (403): never given another
  identity, and there is no owner/admin fallback, because no shared account
  exists to fall back to;
* no signed-in user (indexing, warm-up, a health sweep): the connection's saved
  secret alone, with which the client can do nothing. Each member's catalog is
  built by a run of their own.

What the source answered the last time the member's access was checked is kept
on a status-only marker row (no secret), like the Kerberos SSO verification:
it drives "Connected" against "KMS has no user for your email" in the UI.
"""

from __future__ import annotations

import re

from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode

MEMBER_EMAIL_MODE = "member_email"
# A refusal is trusted for this long, then the member is offered again: an
# account added on the source later must not need an administrator here.
REFUSAL_TTL = timedelta(minutes=15)


def member_email(connection: Any) -> bool:
    """True when members of this connection act as the account with their own login email."""
    return (
        (getattr(connection, "auth_policy", None) or "system_only") == "user_required"
        and MEMBER_EMAIL_MODE in (getattr(connection, "allowed_user_auth_modes", None) or [])
    )


def usable_email(user: Any) -> Optional[str]:
    """The member's login email when it may name them on a source, else None."""
    email = (getattr(user, "email", None) or "").strip()
    if not email or not getattr(user, "is_verified", False) or not getattr(user, "is_active", True):
        return None
    return email


def identity_fields(user: Any) -> dict:
    """The fields that name ``user`` to the client. 403 when their email cannot be used."""
    email = usable_email(user)
    if email is None:
        raise AppError.forbidden(
            ErrorCode.MEMBER_IDENTITY_EMAIL_UNVERIFIED,
            "This connection signs you in with your BOW login email, and that email is not verified yet. "
            "Verify your email, or ask an admin.",
        )
    return {"member_email": email}


_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def test_identity(test_as_email: Optional[str]) -> Optional[dict]:
    """The fields naming the email an admin asked one connection test to run as, or None.

    The person setting a connection up may have no account on the source. The
    email is used for that one test and is never stored. Only the routes an
    admin tests a connection through accept it: whoever holds the connection's
    secret can already sign in as anyone, so it grants nothing new.
    """
    email = (test_as_email or "").strip()
    if not email:
        return None
    if len(email) > 254 or not _EMAIL_RE.fullmatch(email):
        raise AppError.bad_request(
            ErrorCode.MEMBER_IDENTITY_TEST_EMAIL_INVALID, "Test as: enter a valid email address.")
    return {"member_email": email}


def credentials_for_test(ds_type: str, config: Any, credentials: Optional[dict], user: Any,
                         test_as_email: Optional[str] = None) -> Optional[dict]:
    """The credentials a not-yet-saved connection is tested with.

    An auth variant that signs members in by their own identity has no account
    of its own, so the test runs as ``user`` (the admin filling the form), or as
    ``test_as_email`` when they gave one. Any other variant gets its credentials
    back unchanged. 403 when ``user`` is the identity and has no usable email.
    """
    from app.schemas.data_source_registry import member_identity_for

    if member_identity_for(ds_type, config) != "email":
        return credentials
    return {**(credentials or {}), **(test_identity(test_as_email) or identity_fields(user))}


def resolve_member_email_credentials(connection: Any, user: Any, test_as_email: Optional[str] = None) -> dict:
    """The connection's saved secret plus the fields naming ``user``. Never falls back.

    ``test_as_email`` (an admin's connection test only) names another email for that one call.
    """
    identity = test_identity(test_as_email) or identity_fields(user)
    try:
        base = connection.decrypt_credentials() or {}
    except Exception:
        base = {}
    return {**base, **identity}


def _marker(row: Any):
    return row if (row is not None and getattr(row, "auth_mode", None) == MEMBER_EMAIL_MODE) else None


def _signed_out(marker: Any) -> bool:
    return bool(marker is not None and (getattr(marker, "metadata_json", None) or {}).get("signed_out"))


async def is_signed_out(db: AsyncSession, connection: Any, user: Any) -> bool:
    """Whether ``user`` chose Sign out on this connection (members are signed in until they do)."""
    from app.services.connection_identity import get_user_conn_cred_row

    if user is None:
        return False
    return _signed_out(_marker(await get_user_conn_cred_row(db, connection, user)))


async def require_signed_in(db: AsyncSession, connection: Any, user: Any) -> None:
    """403 (the sign-in-required error every caller already handles) for a member who signed out."""
    if await is_signed_out(db, connection, user):
        from app.services.access_errors import CredentialsRequiredError

        raise CredentialsRequiredError("User credentials required: you are signed out of this connection. Sign in to use it.")


async def sign_in_member(db: AsyncSession, connection: Any, user: Any) -> None:
    """End a sign-out: the member is signed in by their email again from the next call."""
    from app.services.connection_identity import get_user_conn_cred_row

    row = _marker(await get_user_conn_cred_row(db, connection, user))
    if _signed_out(row):
        row.metadata_json = {key: value for key, value in (row.metadata_json or {}).items() if key != "signed_out"}
        db.add(row)
        await db.commit()


async def sign_out_member(db: AsyncSession, connection: Any, user: Any) -> None:
    """Record that ``user`` signed out: nothing is read from the source as them until they sign in again.

    Nothing was stored for them, so there is no credential to delete: the
    marker row keeps the choice, their pooled session is dropped and their own
    file list is removed.
    """
    from sqlalchemy import delete

    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.models.user_data_source_overlay import UserDataSourceTable
    from app.services.connection_identity import get_user_conn_cred_row

    row = _marker(await get_user_conn_cred_row(db, connection, user))
    if row is None:
        row = UserConnectionCredentials(
            connection_id=str(connection.id), user_id=str(user.id),
            organization_id=str(connection.organization_id),
            auth_mode=MEMBER_EMAIL_MODE, is_active=True, is_primary=True)
        row.encrypt_credentials({})
    email = (getattr(user, "email", None) or "").strip()
    row.metadata_json = {"email": email, "last_error": None, "signed_out": True,
                         "checked_at": datetime.utcnow().isoformat()}
    row.last_used_at = None
    db.add(row)
    await db.execute(delete(UserDataSourceTable).where(
        UserDataSourceTable.connection_id == str(connection.id),
        UserDataSourceTable.user_id == str(user.id)))
    await db.commit()
    if getattr(connection, "type", None) == "kms_lighthouse" and email:
        from app.data_sources.clients.kms_lighthouse_client import forget_member_sessions

        forget_member_sessions(email)


def _recent_refusal(marker: Any, email: str) -> bool:
    """The source refused this very email recently enough to keep answering for it."""
    metadata = (getattr(marker, "metadata_json", None) or {}) if marker is not None else {}
    if not metadata.get("last_error") or metadata.get("email") != email:
        return False
    try:
        checked = datetime.fromisoformat(metadata.get("checked_at") or "")
    except ValueError:
        return False
    return datetime.utcnow() - checked < REFUSAL_TTL


async def build_member_email_status(db: AsyncSession, connection: Any, user: Any, last_checked=None,
                                    *, cred_index=None):
    """Per-user status with no stored secret: usable whenever the email is,
    "success" once a check passed, "offline" while a recent check was refused."""
    from app.schemas.data_source_schema import DataSourceUserStatus
    from app.services.connection_identity import get_user_conn_cred_row

    email = usable_email(user)
    if email is None:
        return DataSourceUserStatus(
            has_user_credentials=False, auth_mode=MEMBER_EMAIL_MODE,
            connection="not_connected", effective_auth="none", last_checked_at=last_checked)
    row = (cred_index.connection_row(connection.id) if cred_index is not None
           else await get_user_conn_cred_row(db, connection, user))
    marker = _marker(row)
    if _signed_out(marker):
        # Their own choice: not connected, and the UI offers Sign in.
        return DataSourceUserStatus(
            has_user_credentials=False, auth_mode=MEMBER_EMAIL_MODE, connection="not_connected",
            effective_auth="none", account_identity=email,
            last_checked_at=getattr(marker, "updated_at", None) or last_checked)
    if _recent_refusal(marker, email):
        # The source has no account for this email (or refused it): nothing to
        # read as, and nobody else's access to hand over.
        return DataSourceUserStatus(
            has_user_credentials=False, auth_mode=MEMBER_EMAIL_MODE, connection="offline",
            effective_auth="none", account_identity=email,
            last_checked_at=getattr(marker, "updated_at", None) or last_checked)
    metadata = (getattr(marker, "metadata_json", None) or {}) if marker is not None else {}
    verified = bool(marker is not None and marker.last_used_at and not metadata.get("last_error")
                    and metadata.get("email") == email)
    return DataSourceUserStatus(
        has_user_credentials=True, auth_mode=MEMBER_EMAIL_MODE, is_primary=True,
        last_used_at=getattr(marker, "last_used_at", None) if verified else None,
        connection="success" if verified else "unknown", effective_auth="user",
        account_identity=email,
        credentials_id=str(marker.id) if marker is not None and getattr(marker, "id", None) else None,
        last_checked_at=(getattr(marker, "last_used_at", None) if verified else None) or last_checked)


async def record_member_email_check(db: AsyncSession, connection: Any, user: Any, success: bool,
                                    error: Optional[str] = None, *, sign_in: bool = False) -> None:
    """Upsert the member's status-only marker row with the outcome of one access check.

    A member who signed out stays signed out whatever a background run found:
    only their own Sign in (``sign_in=True``) clears that.
    """
    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.services.connection_identity import get_user_conn_cred_row

    row = _marker(await get_user_conn_cred_row(db, connection, user))
    if _signed_out(row) and not sign_in:
        return
    if row is None:
        row = UserConnectionCredentials(
            connection_id=str(connection.id), user_id=str(user.id),
            organization_id=str(connection.organization_id),
            auth_mode=MEMBER_EMAIL_MODE, is_active=True, is_primary=True)
        row.encrypt_credentials({})
    now = datetime.utcnow()
    row.metadata_json = {
        "email": (getattr(user, "email", None) or "").strip(),
        "last_error": None if success else (error or "access check failed"),
        "checked_at": now.isoformat(),
    }
    if success:
        row.last_used_at = now
    db.add(row)
    await db.commit()
