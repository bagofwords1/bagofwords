from sqlalchemy import Boolean, Column, String, false
from sqlalchemy.orm import relationship
from app.models.base import BaseSchema
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.models.report import Report
from app.models.git_repository import GitRepository  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (git_repository, metadata_indexing_job, metadata_resource)
from app.models.prompt import Prompt  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (prompt, prompt_data_source_association)
from app.models.external_platform import ExternalPlatform  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (external_platform)
from app.models.external_user_mapping import ExternalUserMapping  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (external_user_mapping)
from app.models.instruction import Instruction  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (instruction, instruction_feedback_event, instruction_label, instruction_stats …)

class Organization(BaseSchema):
    __tablename__ = "organizations"
    
    withhold_unverified_company_content = Column(Boolean, nullable=False, server_default=false())
    name = Column(String, unique=True, nullable=False)
    description = Column(String, nullable=True)
    
    memberships = relationship("Membership", back_populates="organization")
    reports = relationship("Report", back_populates="organization")
    users = relationship("User", secondary="memberships", back_populates="organizations", overlaps="memberships")
    files = relationship("File", back_populates="organization")
    data_sources = relationship("DataSource", back_populates="organization")
    connections = relationship("Connection", back_populates="organization")
    llm_providers = relationship("LLMProvider", back_populates="organization")
    llm_models = relationship("LLMModel", back_populates="organization")
    git_repositories = relationship("GitRepository", back_populates="organization")
    prompts = relationship("Prompt", back_populates="organization")
    # to-one: 'joined' folds settings into the Organization query instead of a
    # separate selectin round-trip. Org objects get pulled through many graphs
    # per request (report.user, query.organization, ...), each of which was
    # firing its own settings selectin (~7 per report GET); joined removes them.
    settings = relationship("OrganizationSettings", uselist=False, back_populates="organization", cascade="all, delete-orphan", lazy='joined')
    completion_feedbacks = relationship("CompletionFeedback", back_populates="organization", cascade="all, delete-orphan", lazy='select')
    
    # External platform relationships   
    external_platforms = relationship("ExternalPlatform", back_populates="organization", cascade="all, delete-orphan")
    external_user_mappings = relationship("ExternalUserMapping", back_populates="organization", cascade="all, delete-orphan")

    instructions = relationship("Instruction", back_populates="organization")
    queries = relationship("Query", back_populates="organization")
    entities = relationship("Entity", back_populates="organization")

    # RBAC
    roles = relationship("Role", back_populates="organization", cascade="all, delete-orphan")
    groups = relationship("Group", back_populates="organization", cascade="all, delete-orphan")

    async def get_default_llm_model(self, db):
        """Get the default LLM model for the organization.
        
        Args:
            db: AsyncSession instance
        
        Returns:
            LLMModel: The enabled model marked as default, or the first enabled model if no default,
                     or None if no enabled models exist
        """
        # Load organization with llm_models relationship
        stmt = (
            select(Organization)
            .options(selectinload(Organization.llm_models))
            .filter(Organization.id == self.id)
        )
        
        result = await db.execute(stmt)
        org = result.scalar_one()
        
        # First try to find an enabled default model
        for model in org.llm_models:
            if model.is_default and model.is_enabled:
                return model
        
        # If no enabled default found, return first enabled model
        for model in org.llm_models:
            if model.is_enabled:
                return model
                
        return None
    
    async def get_subscription(self, db):
        return None
    
    async def get_completions(self, db):
        stmt = (
            select(Report)
            .join(Report.completions)
            .where(Report.organization_id == self.id)
        )
        result = await db.execute(stmt)
        return result.scalars().all()

    async def get_settings(self, db):
        """Get organization settings, creating them if they don't exist.
        
        Args:
            db: AsyncSession instance
        
        Returns:
            OrganizationSettings: The organization settings object
        """

        # ``Organization.settings`` is joined into every Organization load.
        # Re-querying it here made hot request paths (including completion
        # startup) pay another database round-trip each time they asked for the
        # same row. Inspect ``__dict__`` so this fast path never triggers an
        # async lazy load when a specialized query deliberately omitted the
        # relationship. A loaded ``None`` still follows the query/create path
        # below to preserve the concurrent-create safety of the old behavior.
        loaded_settings = self.__dict__.get("settings")
        if loaded_settings is not None:
            return loaded_settings
        
        # Try to load settings from the database
        stmt = select(OrganizationSettings).filter(OrganizationSettings.organization_id == self.id)
        result = await db.execute(stmt)
        settings = result.scalar_one_or_none()
        # If no settings exist, create them
        if settings is None:
            settings = OrganizationSettings(organization_id=self.id)
            db.add(settings)
            await db.flush()
            self.settings = settings
        
        return settings

from app.models.organization_settings import OrganizationSettings
