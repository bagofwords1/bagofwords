"""Whether a sign-in is the account's first one.

``users.last_login`` stays empty until the account signs in, and every sign-in
path stamps it. Read before that stamp, an empty value means this sign-in is the
first; the ``auth.login`` audit event carries the answer as
``details.first_login`` so an administrator can tell a person who just started
using the workspace from one who has been signing in all along.
"""
import logging
from typing import Optional

from sqlalchemy import select

logger = logging.getLogger(__name__)


async def is_first_login(user_id) -> Optional[bool]:
    """True if the account has never signed in, False if it has.

    None when the answer cannot be read; callers leave the flag out rather
    than record a guess.
    """
    from app.dependencies import async_session_maker
    from app.models.user import User

    try:
        async with async_session_maker() as db:
            row = (await db.execute(
                select(User.id, User.last_login).where(User.id == str(user_id))
            )).first()
    except Exception as exc:
        logger.warning("Could not read last_login for user %s: %s", user_id, type(exc).__name__)
        return None
    if row is None:
        return None
    return row.last_login is None


def with_first_login(details: Optional[dict], first_login: Optional[bool]) -> dict:
    """``details`` with ``first_login`` added when it is known."""
    out = dict(details or {})
    if first_login is not None:
        out["first_login"] = first_login
    return out
