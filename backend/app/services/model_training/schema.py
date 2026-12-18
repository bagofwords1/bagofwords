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
    learning_rate: float = Field(default=0.0002, ge=0.00001, le=0.001)
    max_seconds: int = Field(default=1800, ge=120, le=3600)
    # Defaults follow common open-source LoRA practice (benchmarked against
    # Axolotl's reference configs): adapt every linear layer, warm up then
    # decay the rate, validate several times an epoch and keep the best step.
    target_modules: Literal["all-linear", "attention"] = "all-linear"
    lora_dropout: float = Field(default=0.05, ge=0, le=0.3)
    warmup_ratio: float = Field(default=0.1, ge=0, le=0.5)
    gradient_accumulation_steps: int = Field(default=2, ge=1, le=16)
    max_grad_norm: float = Field(default=1.0, gt=0, le=10)
    evals_per_epoch: int = Field(default=4, ge=1, le=20)
    patience: int = Field(default=3, ge=1, le=20, description="Validation checks without improvement before stopping")


class Example(BaseModel):
    question: str = Field(min_length=1, max_length=12000)
    answer: str = Field(min_length=1, max_length=12000)


class PrepareDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    compare_models: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Authorized models to compare after decision training. Only when requested.",
    )
    step_id: str | None = Field(default=None, min_length=1)
    model_type: Literal["generative", "decision"] = "generative"
    input_columns: list[str] = Field(default_factory=list, max_length=64)
    target_column: str | None = None
    messages_column: str | None = None
    run_id_column: str | None = None
    group_column: str | None = None
    question: str | None = Field(default=None, min_length=1, max_length=1000)
    label_source: Literal["teacher", "reviewed", "outcome", "unknown"] = "unknown"
    confidence_column: str | None = None
    baseline_column: str | None = None
    teacher_column: str | None = None
    compute_hourly_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    engine: Literal["qwen", "words"] = Field(
        default="qwen",
        description="Decision models only. words is a hashed-words regression with no transformer. "
        "Choose it when the draft's baselines show it matches the Qwen head.",
    )
    # A head trains in seconds on cached states, so its budget is its own and
    # not the LoRA recipe's. Validation picks the rate and the stopping epoch.
    max_epochs: int | None = Field(default=None, ge=1, le=2000)
    patience: int | None = Field(default=None, ge=1, le=500)
    learning_rates: list[float] = Field(default_factory=list, max_length=6)
    monthly_cases: int | None = Field(default=None, gt=0, le=1000000000)
    baseline_cost_per_case_usd: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=100)
    agent_ids: list[str] = Field(default_factory=list, max_length=10)
    examples: list[Example] = Field(default_factory=list, max_length=500)
    include_reviewed_traces: bool | None = None
    recipe: Recipe = Field(default_factory=Recipe)

    @model_validator(mode="after")
    def validate_source(self):
        if self.compare_models and self.model_type != "decision":
            raise ValueError("Only decision models support holdout comparisons")
        if self.model_type != "decision" and (
            self.engine != "qwen" or self.max_epochs or self.patience or self.learning_rates
        ):
            raise ValueError("engine, max_epochs, patience and learning_rates apply to decision models only")
        if any(not 0.00001 <= rate <= 0.1 for rate in self.learning_rates):
            raise ValueError("Learning rates must be between 0.00001 and 0.1")
        if self.model_type == "decision":
            if self.target_column in {self.teacher_column, self.baseline_column} and self.target_column:
                raise ValueError("Separate comparison predictions from the training label")
            if set(self.input_columns).intersection(
                [self.confidence_column, self.baseline_column, self.teacher_column]
            ):
                raise ValueError("Keep label, confidence and comparison columns out of model inputs")
            if self.question is not None and not self.question.strip():
                raise ValueError("Provide a question")
        if not self.step_id:
            if (
                self.model_type == "decision"
                or self.input_columns
                or self.target_column
                or self.messages_column
                or self.run_id_column
                or self.group_column
            ):
                raise ValueError("Provide the source step_id")
            return self
        if self.examples or ("include_reviewed_traces" in self.model_fields_set and self.include_reviewed_traces):
            raise ValueError("A Step must be the only source for a training run")
        if self.messages_column or self.run_id_column:
            if (
                self.model_type != "generative"
                or self.input_columns
                or self.target_column
                or (self.messages_column and self.run_id_column)
            ):
                raise ValueError("Select exactly one trajectory source")
        elif (
            not self.input_columns
            or not self.target_column
            or self.target_column in self.input_columns
            or len(set(self.input_columns)) != len(self.input_columns)
        ):
            raise ValueError("Choose distinct input columns and a separate target column")
        return self
