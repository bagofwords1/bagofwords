from sqlalchemy import JSON, Column, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from app.models.base import BaseSchema
from app.ee.encryption import EncryptedJSON


class StepUserResult(BaseSchema):
    """Per-viewer snapshot of a step's execution result.

    `Step.data` is the single shared snapshot every viewer of a published
    artifact sees, materialized under whichever identity produced it. When a
    viewer of a shared artifact re-runs the dashboard's queries (either with
    their own data-source credentials or on behalf of the report creator),
    the result lands here — keyed by (step_id, user_id) — so one viewer's
    run never changes what the owner or other viewers see.

    Rows are a cache of derived data. A dashboard refresh marks them stale
    (`stale_at`) instead of deleting them, so a reader keeps their old values
    while their own run is on its way; other rewrites of the shared snapshot
    (owner rerun of a conversation, new step version) still hard-delete them.
    """
    __tablename__ = 'step_user_results'
    __table_args__ = (
        UniqueConstraint(
            'step_id', 'user_id', 'params_fingerprint',
            name='uq_step_user_results_step_user_params',
        ),
    )

    step_id = Column(String(36), ForeignKey('steps.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    organization_id = Column(String(36), ForeignKey('organizations.id'), nullable=False, index=True)
    # Denormalized for cheap per-report invalidation/cleanup
    # Nullable since dashfc01: a viewer's result on a published release has no
    # conversation. Every writer still passes one today.
    report_id = Column(String(36), ForeignKey('reports.id'), nullable=True, index=True)

    # 'success' | 'error'
    status = Column(String(20), nullable=False, default='success')
    status_reason = Column(Text, nullable=True)

    # Same shape as Step.data ({"rows": [...], "columns": [...]})
    data = Column(EncryptedJSON, nullable=True, default=dict)

    # Whose credentials executed the query: 'viewer' | 'creator'
    executed_as = Column(String(20), nullable=False, default='viewer')

    # Stable hash of the resolved param values this result was produced with
    # ('' = no params / defaults). Part of the unique key so one viewer can
    # hold one cached result per parameter combination.
    params_fingerprint = Column(String(64), nullable=False, default='', server_default='')
    # The resolved values themselves, for display/debugging ({} when none).
    applied_params = Column(EncryptedJSON(none_as_null=True), nullable=True, default=None)

    last_run_at = Column(DateTime, nullable=True)
    # The viewer explicitly chose this filter combination at this time.
    # Refreshes replace the result without changing which filters were chosen.
    selected_at = Column(DateTime, nullable=True)
    # Set when the step's shared rows were refreshed after this result ran:
    # the result is kept (a reader sees their old values while a new run is
    # on its way) but is never served as fresh. See viewer_data_policy.
    stale_at = Column(DateTime, nullable=True)

    step = relationship("Step", lazy="selectin")
    user = relationship("User", lazy="selectin")
