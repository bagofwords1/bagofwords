"""Input/output schemas for the browser tools.

Five tools share one session model: `browser_navigate` opens (or reuses) the
report's browser session and returns a `session_id`; the other four take that id.
Refs (`e12`) come from a snapshot and are only valid until the next navigation or
DOM change — a stale ref returns a typed error telling the model to re-snapshot.
"""
from typing import Any, List, Optional

from pydantic import BaseModel, Field, model_validator


class _TitleMixin(BaseModel):
    title: Optional[str] = Field(
        default=None,
        description=(
            "Short human-readable label for this action, active voice, 3-6 words "
            "(e.g. 'Opening the vendor portal'). Shown as the live status line."
        ),
    )


class BrowserNavigateInput(_TitleMixin):
    url: Optional[str] = Field(default=None, description="External URL. Requires an attached browser connection and its allowlist. Supply exactly one of url or artifact_id.")
    artifact_id: Optional[str] = Field(default=None, description="Exact saved page-artifact ID to verify in the real internal viewer. No browser connector required. Supply instead of url.")
    viewport: Optional[dict[str, int]] = Field(default=None, description="Optional browser window size, {width, height} in pixels (320-1920 each), e.g. {width: 390, height: 844} to see a page's mobile layout. A url session keeps the size until you pass another one. Defaults to the connection's size for a url, and to the embedded app width for an artifact_id.")
    session_id: Optional[str] = Field(
        default=None,
        description="Existing browser session to reuse. Omit to open a new session for this report.",
    )

    @model_validator(mode="after")
    def exactly_one_target(self):
        if bool(self.url) == bool(self.artifact_id):
            raise ValueError("Supply exactly one of url or artifact_id")
        if self.viewport is not None and (set(self.viewport) != {"width", "height"} or
                not all(320 <= n <= 1920 for n in self.viewport.values())):
            raise ValueError("viewport must contain width and height between 320 and 1920")
        return self


class BrowserSnapshotInput(_TitleMixin):
    session_id: str = Field(..., description="The browser session to snapshot (from browser_navigate).")
    full: bool = Field(
        default=False,
        description="Include non-interactive containers too. Default false keeps the tree small.",
    )
    max_chars: int = Field(
        default=8000, ge=500, le=40000,
        description="Truncate the snapshot text to this many characters.",
    )
    evidence_for_action_id: Optional[str] = None
    since_cursor: Optional[int] = Field(default=None, ge=0)


class BrowserExtractInput(_TitleMixin):
    session_id: str = Field(..., description="The browser session to read (from browser_navigate).")
    query: Optional[str] = Field(
        default=None,
        description="Optional words to look for. On a page longer than max_chars the inline text is then the passages that mention them (in page order) instead of the top of the page. A page that fits is returned whole.",
    )
    max_chars: int = Field(
        default=12000, ge=500, le=60000,
        description="How much of the page text to return inline. A longer page is saved in full to a file (text_file_id) you can read with read_file.",
    )


class BrowserActInput(_TitleMixin):
    session_id: str = Field(..., description="The browser session to act in (from browser_navigate).")
    ref: str = Field(..., description="Element ref from the most recent snapshot, e.g. 'e12'.")
    action: str = Field(
        ...,
        description="One of: click, type, press, hover, select, scroll.",
    )
    text: Optional[str] = Field(
        default=None,
        description=(
            "Text for 'type', key for 'press' (e.g. 'Enter'), or option label/value for 'select'. "
            "To type a saved secret (a password, a token), write {{secrets.NAME}}; never the value itself."
        ),
    )
    expect_query_update: Optional[dict[str, Any]] = Field(default=None, description="For a backend filter: {params: {...}} using declared names. Automatically expects all affected bound queries. Optional query_ids restricts the check to an explicit subset. Detects controls that send no update; does not execute queries itself.")


class BrowserVisionInput(_TitleMixin):
    session_id: str = Field(..., description="The browser session to screenshot (from browser_navigate).")
    full_page: bool = Field(
        default=False,
        description="Capture the full scrollable page instead of just the viewport.",
    )


class BrowserOutput(BaseModel):
    success: bool = Field(..., description="Whether the action succeeded.")
    session_id: Optional[str] = Field(default=None, description="The browser session id.")
    url: Optional[str] = Field(default=None, description="Current page URL after the action.")
    title: Optional[str] = Field(default=None, description="Current page title.")
    snapshot: Optional[str] = Field(default=None, description="Accessibility snapshot with element refs.")
    text: Optional[str] = Field(default=None, description="Extracted readable text (browser_extract).")
    screenshot_file_id: Optional[str] = Field(default=None, description="File id of a captured screenshot.")
    downloads: Optional[List[dict]] = Field(default=None, description="Files downloaded during the action: [{file_id, filename}].")
    blocked_reason: Optional[str] = Field(
        default=None,
        description="Set when the page needs something the agent can't do: 'authentication', 'captcha', 'allowlist'.",
    )
    truncated: bool = Field(default=False, description="True if snapshot/text was truncated.")
    text_file_id: Optional[str] = Field(
        default=None,
        description="browser_extract: file id holding the page's FULL text when the inline text was truncated. Read it with read_file.",
    )
    text_file_name: Optional[str] = Field(default=None, description="Name of the file in text_file_id.")
    total_chars: Optional[int] = Field(default=None, description="browser_extract: length of the page's full text.")
    error_message: Optional[str] = Field(default=None, description="Error message if the action failed.")
    error_code: Optional[str] = Field(default=None, description="Machine code, e.g. 'stale_ref', 'not_allowed', 'no_session'.")
    artifact: Optional[dict[str, Any]] = None
    action_id: Optional[str] = None
    evidence: Optional[dict[str, Any]] = None
    evidence_id: Optional[str] = None
    next_cursor: Optional[int] = None
    parameters: Optional[list[dict[str, Any]]] = None
    datasets: Optional[list[dict[str, Any]]] = None
    verification_group_id: Optional[str] = None
    readiness: Optional[str] = None
