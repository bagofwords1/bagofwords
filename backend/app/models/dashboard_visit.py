from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, PrimaryKeyConstraint, String

from app.models.base import BaseSchema


class DashboardVisit(BaseSchema):
    """Who opened a published dashboard, and when last (migration prerun01).

    One row per (dashboard, person). The pre-run of a scheduled per-reader
    dashboard (app/services/dashboard_prerun.py) prepares the charts of the
    people who opened it recently. Bumped at most once per
    VISIT_BUMP_SECONDS per person; rows not visited for 90 days are purged.
    """
    __tablename__ = "dashboard_visits"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_dashboard_visits"),
        Index("uq_dashboard_visits_artifact_user", "artifact_id", "user_id", unique=True),
        Index("ix_dashboard_visits_artifact_visited", "artifact_id", "last_visited_at"),
    )

    artifact_id = Column(String(36), ForeignKey("artifacts.id", name="fk_dashboard_visits_artifact_id",
                                                ondelete="CASCADE"), nullable=False)
    user_id = Column(String(36), ForeignKey("users.id", name="fk_dashboard_visits_user_id", ondelete="CASCADE"),
                     nullable=False)
    last_visited_at = Column(DateTime, nullable=False)
    visits = Column(Integer, nullable=False, default=1, server_default="1")
