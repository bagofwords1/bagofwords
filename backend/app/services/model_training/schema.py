from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class TrainingConnection(BaseModel):
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-\d+$", default="us-east-1")
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
    role_arn: str = Field(pattern=r"^arn:aws:iam::\d{12}:role/[A-Za-z0-9+=,.@_/-]+$")
    endpoint: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
    base_component: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
    base_model: str = Field(default="Qwen/Qwen2.5-1.5B-Instruct", pattern=r"^[\w.-]+/[\w.-]+$")
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    context_window: int = Field(default=2048, ge=512, le=8192)
    training_hourly_usd: float = Field(gt=0)
    endpoint_hourly_usd: float = Field(gt=0)
    access_key_id: SecretStr | None = None
    secret_access_key: SecretStr | None = None
    session_token: SecretStr | None = None

    @model_validator(mode="after")
    def credential_pair(self):
        if bool(self.access_key_id) != bool(self.secret_access_key):
            raise ValueError("Both AWS credential fields are required together")
        if self.session_token and not self.access_key_id:
            raise ValueError("A session token requires an access key pair")
        return self


class Recipe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epochs: int = Field(default=2, ge=1, le=5)
    rank: Literal[4, 8, 16] = 8
    learning_rate: float = Field(default=0.0001, ge=0.00001, le=0.001)
    max_seconds: int = Field(default=1800, ge=120, le=3600)


class Example(BaseModel):
    question: str = Field(min_length=1, max_length=12000)
    answer: str = Field(min_length=1, max_length=12000)


class PrepareDataset(BaseModel):
    monthly_cases: int | None = Field(default=None, gt=0, le=1000000000)
    baseline_cost_per_case_usd: float | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=100)
    agent_ids: list[str] = Field(min_length=1, max_length=10)
    examples: list[Example] = Field(default_factory=list, max_length=500)
    include_reviewed_traces: bool = True
    recipe: Recipe = Field(default_factory=Recipe)
