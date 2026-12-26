from __future__ import annotations
from pydantic import BaseModel, Field, validator, model_validator, field_validator
from typing import Optional, Dict, Any, List
import json
from app.schemas.base import OptionalUTCDatetime

# Base Provider Classes
class LLMProviderBase(BaseModel):
    name: str
    provider_type: str  # e.g., "anthropic", "openai", "google"
    config: Optional[Dict[str, Any]] = None

class LLMProviderSchema(LLMProviderBase):
    id: str
    organization_id: str
    is_preset: bool
    is_enabled: bool
    credentials: Optional[dict] = None
    additional_config: Optional[Dict[str, Any]] = None
    models: list[LLMModelSchema] = []

    @validator('models', pre=True)
    def live_models_only(cls, value):
        # The provider relationship includes soft-deleted models; a dialog that
        # echoes them back would trip the provider manager's write check.
        if isinstance(value, (list, tuple)):
            return [m for m in value if getattr(m, "deleted_at", None) is None
                    and not (isinstance(m, dict) and m.get("deleted_at"))]
        return value

    @field_validator("additional_config", mode="after")
    @classmethod
    def _without_server_bookkeeping(cls, value):
        from app.utils.llm_provider_types import LITELLM_INTERNAL_CONFIG_KEYS
        if isinstance(value, dict) and any(k in value for k in LITELLM_INTERNAL_CONFIG_KEYS):
            return {k: v for k, v in value.items() if k not in LITELLM_INTERNAL_CONFIG_KEYS}
        return value

    @model_validator(mode="after")
    def _reasoning_for_this_provider(self):
        from app.ai.llm.reasoning import reasoning_info
        for m in self.models:
            if m.model_kind == "chat" and m.model_id:
                m.reasoning = reasoning_info(m.model_id, m.config, self.provider_type)
        return self

    @validator('config', pre=True)
    def parse_config(cls, value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                raise ValueError('Invalid JSON string for config')
        return value

    class Config:
        from_attributes = True

class LLMProviderCreate(LLMProviderBase):
    credentials: dict  # Will be validated based on the provider type
    models: list[dict] = []

    @validator('credentials')
    def validate_credentials(cls, v, values):
        if 'provider_type' not in values:
            raise ValueError('Provider type must be specified')
        
        credential_schemas = {
            'anthropic': AnthropicCredentials,
            'openai': OpenAICredentials,
            'google': GoogleCredentials,
            'azure': AzureCredentials,
            'custom': CustomCredentials,
            'litellm': LiteLLMCredentials,
            'bedrock': BedrockCredentials,
            'vertex': VertexCredentials,
            'typesafe': TypeSafeCredentials,
        }
        
        schema = credential_schemas.get(values['provider_type'])
        if not schema:
            raise ValueError(f'Unknown provider type: {values["provider_type"]}')
        
        return schema(**v).dict()

class LLMProviderTestConnection(LLMProviderBase):
    # When set, the test targets an already-saved provider. Blank credential
    # fields then fall back to the stored (encrypted) values.
    provider_id: Optional[str] = None
    credentials: dict = {}
    models: list[dict] = []

    @validator('credentials')
    def validate_credentials(cls, v, values):
        if 'provider_type' not in values:
            raise ValueError('Provider type must be specified')

        credential_schemas = {
            'anthropic': AnthropicCredentials,
            'openai': OpenAICredentials,
            'google': GoogleCredentials,
            'azure': AzureCredentials,
            'custom': CustomCredentials,
            'litellm': LiteLLMCredentials,
            'bedrock': BedrockCredentials,
            'vertex': VertexCredentials,
            'typesafe': TypeSafeCredentials,
        }

        schema = credential_schemas.get(values['provider_type'])
        if not schema:
            raise ValueError(f'Unknown provider type: {values["provider_type"]}')

        # For an existing provider, the payload may omit/blank required secrets
        # (they fall back to stored values), so skip strict schema validation
        # and pass the raw partial credentials through.
        if values.get('provider_id'):
            return v

        return schema(**v).dict()

class LLMProviderUpdate(BaseModel):
    name: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    credentials: Optional[dict] = None
    additional_config: Optional[Dict[str, Any]] = None
    models: list[LLMModelSchema] = []


# LiteLLM model discovery

class LiteLLMDiscoverRequest(BaseModel):
    """Where to look: a saved provider (its stored key), unsaved connection
    settings, or a saved provider with edits on top."""
    provider_id: Optional[str] = None
    name: Optional[str] = None
    credentials: Optional[dict] = None

    @model_validator(mode="after")
    def _somewhere_to_look(self):
        if not self.provider_id and not (self.credentials or {}).get("base_url"):
            raise ValueError("A provider or a base URL is required")
        return self


class LiteLLMDiscoveredModel(BaseModel):
    model_id: str
    providers: List[str] = []
    underlying_model: Optional[str] = None
    context_window_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    input_cost_per_million_tokens_usd: Optional[float] = None
    output_cost_per_million_tokens_usd: Optional[float] = None
    supports_vision: Optional[bool] = None
    reasoning: Dict[str, Any]
    # new: never listed before · available: listed before, not added ·
    # added: a model of this provider · missing: added, no longer on the proxy
    status: str
    llm_model_id: Optional[str] = None
    is_enabled: Optional[bool] = None
    is_default: bool = False


class LiteLLMDiscoverResponse(BaseModel):
    source: str
    models: List[LiteLLMDiscoveredModel]
    # What a model gets when the proxy reports no context window.
    default_context_window_tokens: int


class LiteLLMSyncRequest(BaseModel):
    add_model_ids: List[str] = Field(default_factory=list, max_length=2000)
    remove_model_ids: List[str] = Field(default_factory=list, max_length=2000)


class LiteLLMAutoSyncSettings(BaseModel):
    """Adding and removing models by itself only makes sense while the sync runs."""
    auto_sync: bool
    auto_add: bool = False
    auto_prune: bool = False

    @model_validator(mode="after")
    def _add_and_prune_need_sync(self):
        if not self.auto_sync and (self.auto_add or self.auto_prune):
            raise ValueError("auto_add and auto_prune need auto_sync")
        return self


class LiteLLMSyncResponse(BaseModel):
    source: str
    added: List[str]
    removed: List[str]
    kept_defaults: List[str]
    refreshed: int

# Provider-specific Credentials

class HeaderInjectionRule(BaseModel):
    """Forward the signed-in user's identity as an HTTP header on LLM requests.

    ``source`` uses the same whitelisted grammar as MCP context forwarding:
    user.email / user.name / user.id / membership.role /
    membership.attr:<key> / static:<text> (with {atom} interpolation).
    """
    header: str
    source: str


class ProviderHeadersMixin(BaseModel):
    """Custom outbound headers, shared by every provider's credentials.

    Both fields persist to additional_config (not encrypted) — mirroring how
    MCP connections store their ``headers`` / ``header_injection`` config.
    ``headers`` are static key/values sent on every request; ``header_injection``
    rules resolve per-user so gateways/proxies can attribute cost per caller.
    """
    headers: Optional[Dict[str, str]] = None
    header_injection: Optional[List[HeaderInjectionRule]] = None


class AnthropicCredentials(ProviderHeadersMixin):
    api_key: str

class AnthropicConfig(BaseModel):
    max_tokens: Optional[int] = 4096
    temperature: Optional[float] = 0.7

class OpenAICredentials(ProviderHeadersMixin):
    api_key: str
    base_url: Optional[str] = None
    # Per-provider opt-in for native web search (Responses API tool). Persisted
    # to additional_config, not encrypted. Only meaningful without a custom
    # base_url (custom base_url → Chat Completions, which has no web_search).
    enable_web_search: Optional[bool] = None

class BowCredentials(BaseModel):
    api_key: str

class OpenAIConfig(BaseModel):
    max_tokens: Optional[int] = 2048
    temperature: Optional[float] = 0.7

class GoogleCredentials(ProviderHeadersMixin):
    api_key: str

class GoogleConfig(BaseModel):
    max_output_tokens: Optional[int] = 2048
    temperature: Optional[float] = 0.3
    top_p: Optional[float] = 0.8
    top_k: Optional[int] = 40

class AzureCredentials(ProviderHeadersMixin):
    # Azure OpenAI resource root or Azure AI Foundry resource root. Which client
    # serves it is derived, not configured: an Anthropic deployment goes to the
    # Messages API on any Azure hostname, and the OpenAI-shaped routes are
    # chosen from the hostname (see app.ai.llm.llm). Behind an API gateway that
    # republishes the resource under its own path (Azure API Management), the
    # gateway's deployment URL with its ?api-version= (see _azure_gateway).
    endpoint_url: str
    # Authentication mode. 'api_key' (default) uses a static Azure OpenAI key.
    # 'entra_client_secret' authenticates as a Microsoft Entra ID service
    # principal (tenant_id + client_id + client_secret); 'entra_default' uses
    # azure-identity's DefaultAzureCredential (managed identity, workload
    # identity, Azure CLI, env vars). Entra modes acquire AAD tokens for the
    # Cognitive Services scope and refresh them automatically.
    auth_mode: str = Field("api_key", description="Authentication mode: 'api_key', 'entra_client_secret', or 'entra_default'")
    api_key: Optional[str] = Field(None, description="Azure OpenAI API key (only for api_key auth mode)")
    tenant_id: Optional[str] = Field(None, description="Entra ID tenant ID (only for entra_client_secret auth mode)")
    client_id: Optional[str] = Field(None, description="Entra ID application (client) ID (only for entra_client_secret auth mode)")
    client_secret: Optional[str] = Field(None, description="Entra ID client secret (only for entra_client_secret auth mode)")
    # Opt-in to Azure OpenAI's Responses API (/openai/v1) instead of Chat
    # Completions. Off by default — only some Azure regions serve Responses.
    # Persisted to additional_config, not encrypted. Ignored under Entra auth
    # modes (the Responses path has no AAD token-provider hook yet).
    use_responses_api: Optional[bool] = None
    # Per-provider opt-in for native web search. Only effective when
    # use_responses_api is on (web search is a Responses-API tool).
    enable_web_search: Optional[bool] = None

    @validator('auth_mode')
    def validate_auth_mode(cls, v):
        allowed = {'api_key', 'entra_client_secret', 'entra_default'}
        if v not in allowed:
            raise ValueError(f"auth_mode must be one of: {', '.join(sorted(allowed))}")
        return v

    @validator('client_secret', always=True)
    def validate_mode_fields(cls, v, values):
        mode = values.get('auth_mode', 'api_key')
        if mode == 'api_key' and not values.get('api_key'):
            raise ValueError('api_key is required for api_key auth mode')
        if mode == 'entra_client_secret':
            missing = [f for f in ('tenant_id', 'client_id') if not values.get(f)]
            if not v:
                missing.append('client_secret')
            if missing:
                raise ValueError(f"entra_client_secret auth mode requires: {', '.join(missing)}")
        return v

class AzureConfig(BaseModel):
    max_tokens: Optional[int] = 2048
    temperature: Optional[float] = 0.7

class CustomCredentials(ProviderHeadersMixin):
    """Credentials for OpenAI-compatible APIs (Ollama, Groq, Together AI, LM Studio, vLLM, etc.)"""
    base_url: str  # Required - the OpenAI-compatible endpoint
    api_key: Optional[str] = None  # Optional - some local servers don't require auth
    verify_ssl: Optional[bool] = True  # Optional - set to False to disable SSL certificate verification
    # Send Anthropic cache_control marks when the model is Claude (LiteLLM and
    # OpenRouter forward them). False for a gateway that rejects the field.
    prompt_cache_markers: Optional[bool] = None
    # Opt-in to the Responses API instead of Chat Completions, for servers that
    # only parse tool calls on /v1/responses (e.g. gpt-oss on vLLM/NIM without
    # a tool-call parser). Persisted to additional_config, not encrypted.
    use_responses_api: Optional[bool] = None

class TypeSafeCredentials(ProviderHeadersMixin):
    """TypeSafe (Jev): a decision-only provider. The endpoint is fixed
    (https://api.typesafe.ai/v1, System One) — only the API key is needed."""
    api_key: str

class CustomConfig(BaseModel):
    max_tokens: Optional[int] = 4096
    temperature: Optional[float] = 0.7

class LiteLLMCredentials(CustomCredentials):
    """A LiteLLM proxy. Same fields as Custom: the proxy speaks the OpenAI API,
    and its model list is read from the proxy instead of typed in."""

class LiteLLMConfig(BaseModel):
    max_tokens: Optional[int] = 4096
    temperature: Optional[float] = 0.7

class BedrockCredentials(ProviderHeadersMixin):
    """Credentials for AWS Bedrock. Supports API key auth, access key auth, or
    IAM auth (from environment); the last two can assume an IAM role."""
    region: str = Field(..., description="AWS region (e.g. us-east-1, eu-west-1)")
    auth_mode: str = Field("iam", description="Authentication mode: 'api_key', 'access_keys', or 'iam'")
    api_key: Optional[str] = Field(None, description="Bedrock API key (only for api_key auth mode)")
    aws_access_key_id: Optional[str] = Field(None, description="AWS access key ID (only for access_keys auth mode)")
    aws_secret_access_key: Optional[str] = Field(None, description="AWS secret access key (only for access_keys auth mode)")
    # Temporary (ASIA...) keys from SSO, `aws sts get-session-token` or a role
    # assumed elsewhere. Stored encrypted. Such keys expire within hours.
    aws_session_token: Optional[str] = Field(None, description="AWS session token for temporary access keys (optional, access_keys auth mode)")
    # Assume this role on top of the base credentials (iam or access_keys) and
    # call Bedrock as the role. Non-secret → additional_config.
    role_arn: Optional[str] = Field(None, description="IAM role ARN to assume before calling Bedrock (optional, iam or access_keys auth mode)")
    external_id: Optional[str] = Field(None, description="External ID the role's trust policy requires (optional)")
    role_session_name: Optional[str] = Field(None, description="Session name for the assumed role (optional, default bow-llm)")

class BedrockConfig(BaseModel):
    max_tokens: Optional[int] = 4096
    temperature: Optional[float] = 0.7

class VertexCredentials(ProviderHeadersMixin):
    """Credentials for Google Cloud Vertex AI.

    One provider serves all three Vertex model families — Claude (Anthropic
    Messages API), Gemini (google-genai) and the third-party MaaS catalog
    (Grok, GLM, Llama… over the OpenAI-compatible surface). Which transport a
    model uses is derived from its model_id, not configured here (see
    app.ai.llm.llm).
    """
    project_id: str = Field(..., title="Project ID", description="Google Cloud project ID (e.g. my-project-123456)")
    # Vertex calls this a 'location'. 'global' is the default because the newer
    # publisher models (Gemini 3.x, and every third-party MaaS model) are
    # served there and nowhere else.
    location: str = Field("global", description="Vertex location, e.g. global, us-east5, europe-west1")
    # Authentication mode. 'adc' (default) uses Application Default Credentials
    # from the environment — GKE Workload Identity, GCE metadata, a mounted
    # GOOGLE_APPLICATION_CREDENTIALS key. 'service_account' authenticates with
    # an explicit service-account key JSON, which is stored encrypted.
    auth_mode: str = Field("adc", description="Authentication mode: 'adc' or 'service_account'")
    service_account_json: Optional[str] = Field(
        None, description="Service account key JSON (only for service_account auth mode)"
    )

    @validator('auth_mode')
    def validate_auth_mode(cls, v):
        allowed = {'adc', 'service_account'}
        if v not in allowed:
            raise ValueError(f"auth_mode must be one of: {', '.join(sorted(allowed))}")
        return v

    @validator('service_account_json', always=True)
    def validate_mode_fields(cls, v, values):
        if values.get('auth_mode') == 'service_account' and not v:
            raise ValueError("service_account_json is required for service_account auth mode")
        return v

class VertexConfig(BaseModel):
    max_tokens: Optional[int] = 4096
    temperature: Optional[float] = 0.7

# Model Classes
class LLMModelBase(BaseModel):
    name: str = None
    model_id: str
    is_default: bool = False
    is_small_default: bool = False
    supports_vision: bool = False
    # Manual admin override for vision. None = follow the catalog; True/False = explicit, survives catalog re-syncs.
    supports_vision_override: Optional[bool] = None
    # Whether the model produces images (e.g. gpt-image-2.5-sunburst). Such models are not chat
    # models and are excluded from the chat/agent model picker.
    supports_image_generation: bool = False
    # Manual admin override for image generation. None = follow the catalog;
    # True/False = explicit (e.g. mark a custom model as an image model), survives
    # catalog re-syncs.
    supports_image_generation_override: Optional[bool] = None
    context_window_tokens: Optional[int] = None
    # Manual admin override for the context window. None = follow the catalog; a value is explicit and survives catalog re-syncs.
    context_window_tokens_override: Optional[int] = None
    max_output_tokens: Optional[int] = None
    input_cost_per_million_tokens_usd: Optional[float] = None
    output_cost_per_million_tokens_usd: Optional[float] = None
    config: Optional[Dict[str, Any]] = None
    # "chat" (default), "decision" (see app.ai.llm.decisions) or "transcription"
    # (speech-to-text, see LLM.transcribe).
    model_kind: str = "chat"

    @field_validator("model_kind", mode="before")
    @classmethod
    def _model_kind(cls, v):
        v = v or "chat"
        if v not in ("chat", "decision", "transcription"):
            raise ValueError("model_kind must be 'chat', 'decision' or 'transcription'")
        return v

class LLMModelSchema(LLMModelBase):
    @field_validator("model_kind", mode="before")
    @classmethod
    def _model_kind(cls, value):
        # Only a completed, deployed training run may create an agent model.
        return value if value == "agent" else super()._model_kind(value)

    id: Optional[str] = None  # Optional for new models
    provider_id: Optional[str] = None  # Optional for new models
    is_preset: bool = False
    is_enabled: bool = True
    is_custom: bool = False
    is_restricted: bool = False
    # Whether this model is the CALLER's personal default (memberships.default_llm_model_id).
    # Computed per-request in LLMService.get_models — not a column.
    is_user_default: bool = False
    # Whether this is the default the CALLER inherits with no personal
    # preference: their group's default, else the org default, else the first
    # model they may use. Computed per-request in LLMService.get_models.
    is_inherited_default: bool = False
    inherited_default_source: Optional[str] = None  # "group" | "org" | "fallback"
    inherited_default_group_name: Optional[str] = None
    # When the CALLER last chatted on this model (their own picks; Auto-routed
    # turns don't count), so pickers can lead with the models they actually
    # use. None = never. Computed per-request in LLMService.get_models.
    last_used_at: OptionalUTCDatetime = None
    # Reasoning capability for the model picker and admin card: whether effort
    # applies, what each level (low/medium/high/max) runs as on this model, the
    # admin's mode / default / raw per-level fields. Derived from model_id +
    # config, never stored.
    reasoning: Optional[Dict[str, Any]] = None

    # Effective decision settings (catalog defaults + admin overrides) for
    # decision models; None for chat models. Derived, never stored.
    decision: Optional[Dict[str, Any]] = None

    @model_validator(mode="after")
    def _derive_reasoning(self):
        if self.model_kind == "decision":
            # Reasoning effort does not apply to decision models.
            self.reasoning = None
            if self.decision is None:
                from types import SimpleNamespace
                from app.ai.llm.decisions import decision_settings
                provider = getattr(self, "provider", None)
                self.decision = decision_settings(SimpleNamespace(
                    model_id=self.model_id, config=self.config, supports_vision=self.supports_vision,
                    provider=SimpleNamespace(provider_type=getattr(provider, "provider_type", None)),
                ))
            return self
        if self.reasoning is None and self.model_id:
            from app.ai.llm.reasoning import reasoning_info
            provider_type = getattr(getattr(self, "provider", None), "provider_type", None)
            self.reasoning = reasoning_info(self.model_id, self.config, provider_type)
        return self

    class Config:
        from_attributes = True

class LLMModelProviderSchema(LLMProviderSchema):
    """The provider nested in a model row: its settings, not its model list.
    Every row of a provider would otherwise repeat all of that provider's models."""

    @validator('models', pre=True)
    def live_models_only(cls, value):
        return []


class LLMModelSchemaWithProvider(LLMModelSchema):
    provider: LLMModelProviderSchema

class LLMModelCreate(LLMModelBase):
    provider_id: str
    is_custom: bool = False

class LLMModelCreateInProvider(LLMModelBase):
    is_custom: bool = False

class LLMModelUpdate(BaseModel):
    name: Optional[str] = None
    # Only editable for custom models on providers whose model ids are
    # deployment/ARN identifiers the admin owns (azure, custom, bedrock).
    model_id: Optional[str] = None
    config: Optional[Dict[str, Any]] = None


# Request-body keys an admin's raw reasoning fields may not set: they would
# replace the conversation, the tools or the model instead of tuning reasoning.
_RESERVED_RAW_KEYS = {
    "model", "modelid", "messages", "input", "contents", "tools", "toolconfig",
    "tool_choice", "stream", "system", "instructions", "system_instruction",
}
_MAX_RAW_PARAMS_CHARS = 8000


class ModelReasoningUpdate(BaseModel):
    """Admin reasoning settings for one model. Omitted fields stay unchanged;
    an explicit null clears that setting."""
    mode: Optional[str] = None           # auto | like | generic | custom | off
    like_model_id: Optional[str] = None  # the known model an opaque deployment behaves like
    default_effort: Optional[str] = None  # the model's own default level
    params: Optional[Dict[str, Dict[str, Any]]] = None  # raw request fields per level

    @validator("mode")
    def _mode(cls, v):
        from app.ai.llm.reasoning import REASONING_MODES
        if v is not None and v not in REASONING_MODES:
            raise ValueError(f"mode must be one of: {', '.join(REASONING_MODES)}")
        return v

    @validator("like_model_id")
    def _like(cls, v):
        v = (v or "").strip()
        return v[:200] or None

    @validator("default_effort", pre=True)
    def _default_effort(cls, v):
        from app.utils.reasoning_effort import USER_EFFORTS, normalize_effort
        e = normalize_effort(v)
        if e is not None and e not in (*USER_EFFORTS, "off"):
            raise ValueError(f"default_effort must be one of: default, off, {', '.join(USER_EFFORTS)}")
        return e

    @validator("params")
    def _params(cls, v):
        from app.utils.reasoning_effort import USER_EFFORTS
        if v is None:
            return None
        cleaned: Dict[str, Dict[str, Any]] = {}
        for level, fields in v.items():
            if level not in (*USER_EFFORTS, "off"):
                raise ValueError(f"params keys must be levels: off, {', '.join(USER_EFFORTS)}")
            if not isinstance(fields, dict):
                raise ValueError(f"params.{level} must be a JSON object")
            bad = sorted(k for k in fields if str(k).lower() in _RESERVED_RAW_KEYS)
            if bad:
                raise ValueError(f"params.{level} may not set {', '.join(bad)}")
            if fields:
                cleaned[level] = fields
        if len(json.dumps(cleaned)) > _MAX_RAW_PARAMS_CHARS:
            raise ValueError(f"params must be under {_MAX_RAW_PARAMS_CHARS} characters of JSON")
        return cleaned or None


class ModelReasoningTest(BaseModel):
    effort: str = "high"

    @validator("effort", pre=True)
    def _effort(cls, v):
        from app.utils.reasoning_effort import USER_EFFORTS, normalize_effort
        e = normalize_effort(v)
        if e not in (*USER_EFFORTS, "off"):
            raise ValueError(f"effort must be one of: off, {', '.join(USER_EFFORTS)}")
        return e
