from sqlalchemy import Column, String, JSON, ForeignKey, Boolean, Text, UniqueConstraint
from sqlalchemy.orm import relationship
from app.models.base import BaseSchema
import json
from cryptography.fernet import Fernet
from app.settings.config import settings
from app.schemas.llm_schema import AnthropicCredentials, OpenAICredentials, GoogleCredentials, BowCredentials, AzureCredentials, CustomCredentials, LiteLLMCredentials, BedrockCredentials, VertexCredentials, TypeSafeCredentials
from app.utils.llm_provider_types import OPENAI_COMPATIBLE_PROVIDER_TYPES

# LLM Provider Classes

LLM_PROVIDER_DETAILS = [
    {
        "type": "openai",
        "name": "OpenAI",
        "description": "OpenAI's API for accessing their LLM models",
        "config": "OpenAIConfig",
        "credentials": OpenAICredentials.schema()
    },
    {
        "type": "anthropic",
        "name": "Anthropic",
        "description": "Anthropic's API for accessing their LLM models",
        "config": "AnthropicConfig",
        "credentials": AnthropicCredentials.schema()
    },
    {
        "type": "azure",
        "name": "Azure OpenAI",
        "description": "Azure OpenAI Service for accessing OpenAI models",
        "config": "AzureConfig",
        "credentials": AzureCredentials.schema()
    },
     {
         "type": "google",
         "name": "Google",
         "description": "Google's API for accessing their LLM models",
         "config": "GoogleConfig",
         "credentials": GoogleCredentials.schema()
     },
     {
         "type": "custom",
         "name": "Custom (OpenAI Compatible)",
         "description": "Connect to any OpenAI-compatible API (Ollama, Groq, Together AI, LM Studio, vLLM, etc.)",
         "config": "CustomConfig",
         "credentials": CustomCredentials.schema()
     },
     {
         "type": "litellm",
         "name": "LiteLLM",
         "description": "Connect a LiteLLM proxy and pick from the models it serves, with their context window, price and reasoning settings.",
         "config": "LiteLLMConfig",
         "credentials": LiteLLMCredentials.schema()
     },
     {
         "type": "bedrock",
         "name": "AWS Bedrock",
         "description": "AWS Bedrock for accessing Claude and other foundation models. Supports API key, access keys, and IAM authentication.",
         "config": "BedrockConfig",
         "credentials": BedrockCredentials.schema()
     },
     {
         "type": "vertex",
         "name": "Google Vertex AI",
         "description": "Google Cloud Vertex AI for accessing Claude, Gemini and third-party models (Grok, GLM, Llama). Supports Application Default Credentials and service account keys.",
         "config": "VertexConfig",
         "credentials": VertexCredentials.schema()
     },
     {
         "type": "typesafe",
         "name": "TypeSafe",
         "description": "TypeSafe Jev decision models (typed questions in, probabilities out). Used by the Auto router to pick a request's starting model; never for chat.",
         "config": "TypeSafeConfig",
         "credentials": TypeSafeCredentials.schema()
     }
]

BOW_PROVIDER_DETAILS = {
    "type": "bow",
    "name": "BOW",
    "description": "BOW's API for accessing their LLM models",
    "config": "BowConfig",
    "credentials": BowCredentials.schema()
}

# Provider types whose model ids are identifiers the admin owns rather than a
# vendor catalog: Azure deployment names, Bedrock model/inference-profile ids,
# Vertex publisher ids (which carry vendor prefixes like ``xai/`` and optional
# ``@version`` suffixes, and differ per project), and whatever an
# OpenAI-compatible server exposes. Those are routinely typo'd or renamed on
# the provider side, so a custom model on one of these providers may have its
# model_id edited in place instead of being deleted and re-added.
EDITABLE_MODEL_ID_PROVIDER_TYPES = {"azure", "bedrock", "vertex", *OPENAI_COMPATIBLE_PROVIDER_TYPES}



class LLMProvider(BaseSchema):
    __tablename__ = "llm_providers"
    __table_args__ = (
        UniqueConstraint('organization_id', 'name', name='uq_llm_providers_org_name'),
    )
    
    name = Column(String, nullable=False)
    provider_type = Column(String, nullable=False)  # 'openai', 'anthropic', etc.
    api_key = Column(Text, nullable=True)  # Nullable because it might use default from config
    api_secret = Column(Text, nullable=True)
    # Encrypted JSON object for secrets beyond the key/secret pair (e.g. an AWS
    # session token for temporary Bedrock keys). Never serialized to the API.
    extra_secrets = Column(Text, nullable=True)
    additional_config = Column(JSON, nullable=True)  # For provider-specific settings
    
    organization_id = Column(String, ForeignKey('organizations.id'), nullable=False)
    organization = relationship("Organization", back_populates="llm_providers")
    
    is_preset = Column(Boolean, default=False, nullable=False)  # If True, cannot be deleted
    is_enabled = Column(Boolean, default=True, nullable=False)  # Can be disabled but not deleted
    use_preset_credentials = Column(Boolean, default=True, nullable=False)
    
    models = relationship("LLMModel", back_populates="provider", lazy="joined")


    def encrypt_credentials(self, api_key: str, api_secret: str):
        fernet = Fernet(settings.bow_config.encryption_key)
        self.api_key = fernet.encrypt(json.dumps(api_key).encode()).decode()
        self.api_secret = fernet.encrypt(json.dumps(api_secret).encode()).decode()

    def decrypt_credentials(self) -> dict:
        fernet = Fernet(settings.bow_config.encryption_key)
        return json.loads(fernet.decrypt(self.api_key.encode()).decode()), json.loads(fernet.decrypt(self.api_secret.encode()).decode())

    def encrypt_extra_secrets(self, secrets: dict):
        """Store ``secrets`` (non-empty values only) encrypted; empty clears."""
        clean = {k: v for k, v in (secrets or {}).items() if v}
        if not clean:
            self.extra_secrets = None
            return
        fernet = Fernet(settings.bow_config.encryption_key)
        self.extra_secrets = fernet.encrypt(json.dumps(clean).encode()).decode()

    def decrypt_extra_secrets(self) -> dict:
        if not self.extra_secrets:
            return {}
        fernet = Fernet(settings.bow_config.encryption_key)
        value = json.loads(fernet.decrypt(self.extra_secrets.encode()).decode())
        return value if isinstance(value, dict) else {}