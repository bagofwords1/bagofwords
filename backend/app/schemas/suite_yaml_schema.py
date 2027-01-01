"""YAML wrappers for suite import/export.

Thin layer over PromptSchema and ExpectationsSpec so existing pydantic
validation covers the bulk of the surface. Only the envelope (SuiteYaml /
CaseYaml) is new.

Portability rules:
- No UUIDs in YAML. Data sources referenced by slug/name; LLM models by
  ``<provider>/<model>`` pair. Resolution happens in TestSuiteService.
- A case is multi-turn iff ``turns`` is set; ``prompt`` and ``turns`` are
  mutually exclusive.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from app.schemas.completion_v2_schema import PromptSchema
from app.schemas.test_expectations import ExpectationsSpec


class PromptYaml(BaseModel):
    """Subset of PromptSchema that is authored in YAML.

    ``model`` is a ``<provider>/<model>`` pair resolved to ``model_id`` by
    the service; ``widget_id`` / ``step_id`` / ``mentions`` are runtime-only
    and not part of the authoring surface.
    """

    content: str
    mode: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None

    def to_prompt_schema(self, *, model_id: Optional[str]) -> PromptSchema:
        return PromptSchema(
            content=self.content,
            mode=self.mode or "chat",
            model_id=model_id,
            reasoning_effort=self.reasoning_effort,
        )


class TurnYaml(BaseModel):
    prompt: PromptYaml


class SeedInstructionYaml(BaseModel):
    """A published instruction the case expects to already exist.

    Seeded org-wide (global, all data sources) at run start, skipped if a
    live instruction with identical text already exists — so re-runs and
    shared orgs stay idempotent.
    """

    text: str
    category: str = "general"


class FixturesYaml(BaseModel):
    """Declarative pre-run state for a case."""

    instructions: List[SeedInstructionYaml] = Field(default_factory=list)
    # Reliability status ("training" | "development" | "ok") applied to every
    # data source attached to the case before the run — used to exercise the
    # maturity-gated knowledge-harness triggers.
    agent_status: Optional[str] = None


class CaseYaml(BaseModel):
    name: str
    prompt: Optional[PromptYaml] = None
    turns: Optional[List[TurnYaml]] = None
    data_source_slugs: Optional[List[str]] = None
    fixtures: Optional[FixturesYaml] = None
    expectations: ExpectationsSpec = Field(default_factory=ExpectationsSpec)
    # Optional per-case tags. Merged with the suite-level tags on import;
    # used by the pytest harness to filter runs via pytest markers and the
    # ``EVAL_TAGS`` env var. Free-form strings but normalized to
    # lowercase/underscore-separated to play well with marker expressions.
    tags: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_of_prompt_or_turns(self) -> "CaseYaml":
        has_prompt = self.prompt is not None
        has_turns = bool(self.turns)
        if has_prompt == has_turns:
            raise ValueError(
                f"case '{self.name}': exactly one of 'prompt' or 'turns' is required"
            )
        return self

    def is_multi_turn(self) -> bool:
        return bool(self.turns)


class SuiteYaml(BaseModel):
    name: str
    description: Optional[str] = None
    data_source_slugs: List[str] = Field(default_factory=list)
    # Suite-level tags apply to every case in the suite. Case-level tags
    # are merged (not replaced) so a case picks up both.
    tags: List[str] = Field(default_factory=list)
    cases: List[CaseYaml]

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SuiteYaml":
        return cls.model_validate(raw)


def normalize_tag(tag: str) -> str:
    """Normalize a tag so it is a valid pytest marker name.

    Lowercases and swaps spaces/hyphens for underscores. Tags with
    characters outside ``[a-z0-9_]`` are left alone — callers may choose
    to reject or accept them.
    """
    return (tag or "").strip().lower().replace("-", "_").replace(" ", "_")


def merge_tags(*tag_lists: List[str]) -> List[str]:
    """Union of tags (order-preserving, dedup'd, normalized)."""
    seen = set()
    out: List[str] = []
    for lst in tag_lists:
        for raw in lst or []:
            t = normalize_tag(raw)
            if not t or t in seen:
                continue
            seen.add(t)
            out.append(t)
    return out
