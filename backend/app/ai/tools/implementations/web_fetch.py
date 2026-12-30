import logging
import re
from typing import Any, AsyncIterator, Dict, List, Type
from urllib.parse import urlparse, urljoin

from curl_cffi import requests as cf_requests  # noqa: F401 - tests patch the shared curl_cffi module through this name
from curl_cffi.requests.exceptions import RequestException, Timeout
from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.http.safe_client import (
    clean_request_headers, is_safe_host, parse_html as _parse_html, pinned_curl_get, same_origin,
)
from app.ai.secrets import CHANNEL_WEB, host_of, resolve_for_send, scrub_for_run
from app.core.url_safety import UnsafeURLError
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.web_fetch import WebFetchInput, WebFetchOutput
from app.ai.tools.schemas import (
    ToolEvent,
    ToolStartEvent,
    ToolProgressEvent,
    ToolEndEvent,
)
from app.ee.audit.tool_audit import log_tool_audit
from app.ai.http.safe_client import _content_type_matches

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 5_000_000
MAX_TEXT_CHARS = 200_000
MAX_TITLE_CHARS = 500
MAX_DESCRIPTION_CHARS = 1_000
MAX_META_ENTRIES = 50
MAX_META_VALUE_CHARS = 500
MAX_JSON_LD_BYTES = 30_000
MAX_HEADINGS = 30
MAX_HEADING_CHARS = 200
REQUEST_TIMEOUT_SECONDS = 30
MAX_REDIRECTS = 5
IMPERSONATE_PROFILE = "chrome131"
HTML_CONTENT_PREFIXES = ("text/html", "application/xhtml+xml")
TEXT_CONTENT_PREFIXES = (
    "text/",
    "application/json",
    "application/xml",
    "application/ld+json",
)
STRIP_TAGS = ("script", "style", "noscript", "nav", "footer", "aside", "svg", "template")
_WHITESPACE_RE = re.compile(r"[ \t\f\v]+")
_NEWLINE_RE = re.compile(r"\n{3,}")


def _is_safe_host(hostname: str) -> bool:
    """True only if every address the hostname resolves to is globally routable
    (rejects private, loopback, link-local, CGNAT, reserved and metadata
    addresses). Used to report a refused redirect with its target; the fetch
    itself is guarded and pinned by ``pinned_curl_get`` (app.core.egress)."""
    return is_safe_host(hostname)


async def _audit(runtime_ctx, **kw) -> None:
    """log_tool_audit, with the run's secret values hidden in the details: an
    audit record is durable and read by people who must not see a key that a
    redirect or a query string carried."""
    if kw.get("details") is not None:
        kw["details"] = scrub_for_run(runtime_ctx, kw["details"])
    await log_tool_audit(runtime_ctx, **kw)


class WebFetchTool(Tool):
    """Fetch the contents of a public HTTP(S) URL."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="web_fetch",
            description="""
Purpose:
Fetch a public HTTP or HTTPS URL and return readable content. For HTML
pages, the agent receives the page title, meta tags (including OpenGraph
and Twitter Cards), any JSON-LD blocks (often containing Product /
NewsArticle / Recipe data), top headings, and the visible body text with
scripts/styles stripped. For JSON / XML / plain text URLs, the raw body
is returned.

Use when:
    - The user references a webpage, article, or public document by URL
    - You need to read a small piece of public web content to answer a question

Do not use when:
    - You need data from a SQL database (use create_data)
    - You need to read an uploaded file (use inspect_data)
    - You need to call an authenticated API (use execute_mcp)
            """,
            category="research",
            version="2.0.0",
            input_schema=WebFetchInput.model_json_schema(),
            output_schema=WebFetchOutput.model_json_schema(),
            tags=["web", "fetch", "http", "research"],
            timeout_seconds=REQUEST_TIMEOUT_SECONDS + 35,
            idempotent=True,
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return WebFetchInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return WebFetchOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        data = WebFetchInput(**tool_input)
        report = runtime_ctx.get("report")
        report_id = str(report.id) if report else None

        organization_settings = runtime_ctx.get("settings")
        if organization_settings:
            enable_web_fetch = organization_settings.get_config("enable_web_fetch")
            if not enable_web_fetch or not enable_web_fetch.value:
                await _audit(
                    runtime_ctx,
                    action="tool.access_blocked_by_policy",
                    resource_type="report",
                    resource_id=report_id,
                    details={"tool": "web_fetch", "policy": "enable_web_fetch"},
                )
                yield ToolEndEvent(
                    type="tool.end",
                    payload={
                        "output": WebFetchOutput(
                            success=False,
                            url=data.url,
                            error_message="Web fetch is disabled for this organization.",
                        ).model_dump(),
                        "observation": {
                            "summary": "web_fetch blocked: enable_web_fetch is disabled",
                            "success": False,
                        },
                    },
                )
                return
        else:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": WebFetchOutput(
                        success=False,
                        url=data.url,
                        error_message="Web fetch is unavailable (missing organization settings).",
                    ).model_dump(),
                    "observation": {"summary": "Missing settings context", "success": False},
                },
            )
            return

        yield ToolStartEvent(
            type="tool.start",
            payload={"title": f"Fetching {data.url}", "url": data.url},
        )

        # The person's secrets ({{secrets.NAME}} in the URL or a header) become
        # values in `send_url` / `request_headers` only. Everything this tool
        # reports, logs or audits uses data.url, which keeps the placeholder;
        # what the server sends back (a redirect address, an error) is scrubbed.
        sending = resolve_for_send(
            runtime_ctx, {"url": data.url, "headers": dict(data.headers or {})},
            target=host_of(data.url), channel=CHANNEL_WEB,
        )
        send_url = sending["url"]
        parsed_url = urlparse(send_url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": WebFetchOutput(
                        success=False,
                        url=data.url,
                        error_message="URL must use http or https and include a hostname.",
                    ).model_dump(),
                    "observation": {"summary": "Invalid URL", "success": False},
                },
            )
            return

        yield ToolProgressEvent(type="tool.progress", payload={"stage": "fetching"})

        current_url = send_url
        # Caller headers (an API key, usually from a secret) go to the origin
        # that was asked for and nowhere a redirect leads: not another host,
        # another port, or the same host over plain http.
        request_headers = clean_request_headers(sending["headers"])
        try:
            for _hop in range(MAX_REDIRECTS + 1):
                try:
                    # Resolve once, validate every address, connect to the
                    # validated one: a rebinding DNS answer is never used.
                    response = await pinned_curl_get(
                        current_url, timeout=REQUEST_TIMEOUT_SECONDS,
                        headers=request_headers if same_origin(current_url, send_url) else None,
                    )
                except UnsafeURLError:
                    await _audit(
                    runtime_ctx,
                        action="tool.web_fetch_blocked_unsafe_host",
                        resource_type="report",
                        resource_id=report_id,
                        details={
                            "tool": "web_fetch",
                            "hostname": urlparse(current_url).hostname,
                            "via_redirect": _hop > 0,
                        },
                    )
                    yield ToolEndEvent(
                        type="tool.end",
                        payload={
                            "output": WebFetchOutput(
                                success=False,
                                url=data.url,
                                final_url=scrub_for_run(runtime_ctx, current_url) if _hop > 0 else None,
                                error_message=(
                                    "Refusing to follow redirect to a non-public address."
                                    if _hop > 0 else "Refusing to fetch a non-public address."
                                ),
                            ).model_dump(),
                            "observation": {"summary": "Blocked non-public host", "success": False},
                        },
                    )
                    return
                status = response.status_code

                if 300 <= status < 400 and status != 304:
                    location = response.headers.get("location")
                    if not location:
                        break
                    redirect_url = urljoin(current_url, location)
                    shown_redirect = scrub_for_run(runtime_ctx, redirect_url)
                    redirect_host = urlparse(redirect_url).hostname
                    if not redirect_host or not _is_safe_host(redirect_host):
                        await _audit(
                    runtime_ctx,
                            action="tool.web_fetch_blocked_unsafe_host",
                            resource_type="report",
                            resource_id=report_id,
                            details={
                                "tool": "web_fetch",
                                "hostname": redirect_host,
                                "via_redirect": True,
                            },
                        )
                        yield ToolEndEvent(
                            type="tool.end",
                            payload={
                                "output": WebFetchOutput(
                                    success=False,
                                    url=data.url,
                                    final_url=shown_redirect,
                                    error_message="Refusing to follow redirect to a non-public address.",
                                ).model_dump(),
                                "observation": {
                                    "summary": "Blocked redirect to non-public host",
                                    "success": False,
                                },
                            },
                        )
                        return
                    current_url = redirect_url
                    continue

                content_type = (response.headers.get("content-type") or "").lower()
                final_url = scrub_for_run(runtime_ctx, str(response.url))
                body_bytes = response.content or b""
                truncated = False
                if len(body_bytes) > MAX_RESPONSE_BYTES:
                    body_bytes = body_bytes[:MAX_RESPONSE_BYTES]
                    truncated = True

                is_html = _content_type_matches(content_type, HTML_CONTENT_PREFIXES)
                is_text = _content_type_matches(content_type, TEXT_CONTENT_PREFIXES) or is_html

                if not is_text:
                    yield ToolEndEvent(
                        type="tool.end",
                        payload={
                            "output": WebFetchOutput(
                                success=True,
                                url=data.url,
                                final_url=final_url,
                                status_code=status,
                                content_type=content_type or None,
                                content=None,
                                truncated=False,
                                error_message=f"Skipped non-text content-type: {content_type or 'unknown'}.",
                            ).model_dump(),
                            "observation": {
                                "summary": f"Fetched {status} ({content_type or 'unknown'}); body skipped",
                                "success": True,
                            },
                        },
                    )
                    return

                encoding = response.encoding or "utf-8"
                try:
                    body_text = body_bytes.decode(encoding, errors="replace")
                except LookupError:
                    body_text = body_bytes.decode("utf-8", errors="replace")

                output = WebFetchOutput(
                    success=True,
                    url=data.url,
                    final_url=final_url,
                    status_code=status,
                    content_type=content_type or None,
                    content=None,
                    truncated=truncated,
                )
                summary_extras: List[str] = []

                if is_html:
                    try:
                        parsed = _parse_html(body_text)
                        output.title = parsed["title"]
                        output.description = parsed["description"]
                        output.metadata = parsed["metadata"] or None
                        output.json_ld = parsed["json_ld"] or None
                        output.headings = parsed["headings"] or None
                        text_body = parsed["text"] or ""
                        if len(text_body) > MAX_TEXT_CHARS:
                            text_body = text_body[:MAX_TEXT_CHARS]
                            output.truncated = True
                        output.content = text_body
                        if output.title:
                            summary_extras.append(f'title="{output.title[:60]}"')
                        if output.json_ld:
                            summary_extras.append(f"{len(output.json_ld)} json-ld block(s)")
                    except Exception as exc:
                        logger.warning(f"web_fetch: HTML parse failed for {final_url}: {exc}")
                        fallback = body_text
                        if len(fallback) > MAX_TEXT_CHARS:
                            fallback = fallback[:MAX_TEXT_CHARS]
                            output.truncated = True
                        output.content = fallback
                        summary_extras.append("parse-failed; raw HTML")
                else:
                    if len(body_text) > MAX_TEXT_CHARS:
                        body_text = body_text[:MAX_TEXT_CHARS]
                        output.truncated = True
                    output.content = body_text

                await _audit(
                    runtime_ctx,
                    action="tool.web_fetch_executed",
                    resource_type="report",
                    resource_id=report_id,
                    details={
                        "tool": "web_fetch",
                        "url": data.url,
                        "final_url": final_url,
                        "status_code": status,
                        "content_type": content_type,
                        "bytes": len(body_bytes),
                        "truncated": output.truncated,
                        "is_html": is_html,
                    },
                )

                summary = f"Fetched {status} ({content_type or 'unknown'}); {len(output.content or '')} chars"
                if output.truncated:
                    summary += " (truncated)"
                if summary_extras:
                    summary += " · " + " · ".join(summary_extras)

                yield ToolEndEvent(
                    type="tool.end",
                    payload={
                        "output": output.model_dump(),
                        "observation": {
                            "summary": summary,
                            "success": True,
                            "url": data.url,
                            "final_url": final_url,
                            "status_code": status,
                            "title": output.title,
                            "description": output.description,
                            "content": output.content,
                            "metadata": output.metadata,
                            "json_ld": output.json_ld,
                            "headings": output.headings,
                            "truncated": output.truncated,
                        },
                    },
                )
                return

            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": WebFetchOutput(
                        success=False,
                        url=data.url,
                        final_url=scrub_for_run(runtime_ctx, current_url),
                        error_message=f"Too many redirects (limit {MAX_REDIRECTS}).",
                    ).model_dump(),
                    "observation": {"summary": "Too many redirects", "success": False},
                },
            )
        except Timeout:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": WebFetchOutput(
                        success=False,
                        url=data.url,
                        error_message=f"Request timed out after {REQUEST_TIMEOUT_SECONDS}s.",
                    ).model_dump(),
                    "observation": {"summary": "Timeout", "success": False},
                },
            )
        except RequestException as e:
            logger.warning("web_fetch: request error for %s: %s", data.url, scrub_for_run(runtime_ctx, str(e)))
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": WebFetchOutput(
                        success=False,
                        url=data.url,
                        error_message=f"Request failed: {e}",
                    ).model_dump(),
                    "observation": {"summary": f"Request failed: {e}", "success": False},
                },
            )
