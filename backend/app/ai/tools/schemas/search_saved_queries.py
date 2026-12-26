from typing import Any, List, Optional

from pydantic import BaseModel, Field, field_validator


# A model covering several languages easily writes a dozen terms, some differing
# only in case. The rest are dropped rather than failing the call.
MAX_TERMS = 20


class SearchSavedQueriesInput(BaseModel):
    """Input schema for the search_saved_queries tool."""

    query: Optional[List[str]] = Field(
        None,
        description=(
            "Search terms, case-insensitive; a saved query matches if ANY term hits its title, "
            "description, slug or a former name. Each term is plain text (a substring, "
            "singular/plural-forgiving), a glob (`rev*month`) or a regex (`\\b(churn|attrition)\\b`), "
            "detected automatically. Pass 2-5 terms in ONE call covering synonyms and the languages "
            "titles may be written in. `*`, or no query, lists every saved query."
        ),
    )
    data_source_ids: Optional[List[str]] = Field(
        None, description="Only saved queries of these agents (data source IDs). Default: every agent in this conversation.",
    )
    limit: int = Field(50, ge=1, le=100, description="Maximum saved queries to return.")
    offset: int = Field(0, ge=0, description="Skip this many, to read the next page.")

    @field_validator("query", "data_source_ids", mode="before")
    @classmethod
    def _one_or_many(cls, value: Any) -> Any:
        return [value] if isinstance(value, str) else value

    @field_validator("query")
    @classmethod
    def _distinct_terms(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        distinct = {t.strip().casefold(): t.strip() for t in reversed(value or []) if t.strip()}
        return list(reversed(distinct.values()))[:MAX_TERMS]


class SavedQueryParameter(BaseModel):
    name: str
    type: Optional[str] = None
    required: bool = False
    options: List[str] = Field(default_factory=list)


class SavedQueryAgent(BaseModel):
    id: str
    name: str


class SearchSavedQueriesItem(BaseModel):
    id: str
    title: str
    type: Optional[str] = None
    description: Optional[str] = None
    parameters: List[SavedQueryParameter] = Field(default_factory=list)
    agents: List[SavedQueryAgent] = Field(default_factory=list)


class SearchSavedQueriesOutput(BaseModel):
    """Output schema for the search_saved_queries tool."""

    success: bool = Field(..., description="Whether the search succeeded")
    saved_queries: List[SearchSavedQueriesItem] = Field(default_factory=list)
    total: int = Field(0, description="How many match, over all pages.")
    offset: int = 0
    catalog_total: int = Field(0, description="How many saved queries were searched.")
    message: Optional[str] = None
