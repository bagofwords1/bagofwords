"""Deliver long-running training results only to the authorized draft owner."""

import logging
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import defer

from app.models.membership import Membership
from app.models.model_training import ModelTrainingRun as Run
from app.models.notification import SOURCE_MODEL_TRAINING
from app.models.organization import Organization
from app.models.user import User
from app.services.email_strings import strings_for
from app.services.inbox_service import inbox_service
from app.services.notification_service import notification_service
from app.settings.config import settings

logger = logging.getLogger(__name__)


async def finished(db, run_id, status, ended_at=None):
    """Called by the single worker winning the conditional transition out of training."""
    if status not in {"trained", "failed"}:
        return
    try:
        await _deliver(db, run_id, status, ended_at or datetime.utcnow())
    except Exception:
        # Delivery must never turn a successful job into a failed one.
        logger.exception("Unable to deliver completion notice for training run %s", run_id)


async def _deliver(db, run_id, status, ended_at):
    from app.dependencies import _locale_from_org
    from app.services.model_training.service import authorize

    run = await db.scalar(select(Run).options(defer(Run.dataset)).where(Run.id == run_id, Run.deleted_at.is_(None)))
    if not run or not run.started_at or ended_at - run.started_at <= timedelta(minutes=5):
        return
    org = await db.get(Organization, run.organization_id)
    user = await db.scalar(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(
            Membership.organization_id == run.organization_id,
            Membership.deleted_at.is_(None),
            User.id == run.created_by,
            User.is_active.is_(True),
        )
    )
    if not org or not user:
        return
    try:
        await authorize(db, org, user, run.agent_ids, permission=None)
    except HTTPException:
        return
    locale = _locale_from_org(org) or settings.bow_config.i18n.default_locale
    title = strings_for(locale, "model_training")[status]
    path = f"/agents/models/{run_id}"
    org_id, email, name = org.id, user.email, run.name
    await inbox_service.notify_users(
        db,
        organization_id=org_id,
        user_ids=[user.id],
        source=SOURCE_MODEL_TRAINING,
        type=f"model_training_{status}",
        title=title,
        body=name,
        link=path,
        severity="info" if status == "trained" else "error",
        source_id=run_id,
        group_key=f"training:{run_id}",
    )
    url = settings.bow_config.base_url.rstrip("/") + path
    sent = await notification_service.send_custom_email(
        recipients=[email],
        subject=title,
        body=f"{title}\n{name}\n\n{url}",
        db=db,
        organization_id=org_id,
        purpose="system",
    )
    if sent.status != "sent":
        logger.warning("Training completion email unavailable for %s", run_id)
