from sqlalchemy import DateTime, JSON, Column, ForeignKey, String

from app.ee.encryption import EncryptedJSON
from app.models.base import BaseSchema


class ModelTrainingRun(BaseSchema):
    __tablename__ = "model_training_runs"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    # Cleared when retention deletes the conversation; the trained model stays.
    report_id = Column(String(36), ForeignKey("reports.id"), nullable=True, index=True)
    created_by = Column(String(36), ForeignKey("users.id"), nullable=False)
    provider_id = Column(String(36), ForeignKey("llm_providers.id"), nullable=True)
    output_model_id = Column(String(36), ForeignKey("llm_models.id"))
    name = Column(String, nullable=False)
    agent_ids = Column(JSON, nullable=False)
    recipe = Column(JSON, nullable=False)
    decision_head = Column(EncryptedJSON(none_as_null=True), nullable=True)
    dataset = Column(EncryptedJSON, nullable=False)
    started_at = Column(DateTime, nullable=True)
    trained_at = Column(DateTime, nullable=True)
    status = Column(String, nullable=False, default="draft")
    metrics = Column(JSON, nullable=False, default=dict)
    failure = Column(String)
