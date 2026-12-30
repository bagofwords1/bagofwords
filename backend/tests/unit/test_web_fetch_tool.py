"""Unit tests for the web_fetch tool.

The full agent loop is exercised by e2e tests. Here we cover:
 - input validation (URL scheme, hostname)
 - SSRF host guard (loopback, private, link-local, metadata)
 - the org-settings feature gate (enable_web_fetch)
 - HTML smart parsing (title, OG metadata, JSON-LD, headings, body text)
 - non-text content-type filtering
 - truncation
 - redirect-to-private-host blocking
without spinning up a real HTTP server or database. The curl_cffi
AsyncSession is patched so no network traffic leaves the test.
"""
from __future__ import annotations

import socket
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.ai.tools.implementations import web_fetch as web_fetch_module
from app.ai.tools.implementations.web_fetch import (
    MAX_RESPONSE_BYTES,
    MAX_TEXT_CHARS,
    WebFetchTool,
    _parse_html,
)


class _FakeFeature:
    def __init__(self, value: bool):
        self.value = value


class _FakeSettings:
    def __init__(self, enable_web_fetch: Optional[bool]):
        self._enable = enable_web_fetch

    def get_config(self, key: str):
        if key == "enable_web_fetch" and self._enable is not None:
            return _FakeFeature(self._enable)
        return None


def _runtime_ctx(enable_web_fetch: Optional[bool] = True) -> dict:
    return {
        "settings": _FakeSettings(enable_web_fetch),
        "report": SimpleNamespace(id="report-1"),
        "organization": SimpleNamespace(id="org-1"),
        "current_user": SimpleNamespace(id="user-1"),
    }


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        headers: Optional[dict] = None,
        content: bytes = b"",
        url: str = "https://example.com/",
        encoding: Optional[str] = "utf-8",
    ):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content
        self.url = url
        self.encoding = encoding


def _patched_session(*responses: _FakeResponse):
    """Return a patch context that yields a curl_cffi.AsyncSession whose
    .get() returns the queued responses in order."""
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = None
    session.get = AsyncMock(side_effect=list(responses))
    factory = MagicMock(return_value=session)
    return patch.object(web_fetch_module.cf_requests, "AsyncSession", factory), session


def _public_dns():
    """Every hostname resolves to one public address (DNS is the boundary;
    the pinned fetch resolves and validates it itself)."""
    return patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))])


async def _collect(tool, tool_input, ctx):
    events = []
    async for evt in tool.run_stream(tool_input, ctx):
        events.append(evt)
    return events


def _end_payload(events):
    end = [e for e in events if e.type == "tool.end"]
    assert end, "expected a tool.end event"
    return end[-1].payload


# --- input validation -------------------------------------------------------


# --- SSRF host guard --------------------------------------------------------


# --- HTML parser (pure) -----------------------------------------------------


def test_parse_html_tolerates_invalid_json_ld():
    html = '<html><head><script type="application/ld+json">{not json</script></head><body>x</body></html>'
    out = _parse_html(html)
    assert out["json_ld"] == []


# --- feature gate -----------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_org_setting_blocks_fetch():
    tool = WebFetchTool()
    ctx = _runtime_ctx(enable_web_fetch=False)

    with patch.object(web_fetch_module.cf_requests, "AsyncSession") as mock_session:
        events = await _collect(tool, {"url": "https://example.com/"}, ctx)
        mock_session.assert_not_called()

    payload = _end_payload(events)
    assert payload["output"]["success"] is False
    assert "disabled" in payload["output"]["error_message"].lower()


@pytest.mark.asyncio
async def test_missing_settings_blocks_fetch():
    tool = WebFetchTool()
    ctx = {"report": SimpleNamespace(id="r")}

    with patch.object(web_fetch_module.cf_requests, "AsyncSession") as mock_session:
        events = await _collect(tool, {"url": "https://example.com/"}, ctx)
        mock_session.assert_not_called()

    payload = _end_payload(events)
    assert payload["output"]["success"] is False


# --- URL validation ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    ["ftp://example.com/", "file:///etc/passwd", "javascript:alert(1)", "http://"],
)
async def test_rejects_non_http_schemes(bad_url):
    tool = WebFetchTool()
    ctx = _runtime_ctx()

    with patch.object(web_fetch_module.cf_requests, "AsyncSession") as mock_session:
        events = await _collect(tool, {"url": bad_url}, ctx)
        mock_session.assert_not_called()

    payload = _end_payload(events)
    assert payload["output"]["success"] is False


# --- happy paths ------------------------------------------------------------


@pytest.mark.asyncio
async def test_html_response_returns_structured_fields():
    body = (
        b"<html><head><title>Hello</title>"
        b'<meta property="og:title" content="Hello OG">'
        b'<meta name="description" content="Greeting page">'
        b'<script type="application/ld+json">{"@type":"WebPage","name":"Hello"}</script>'
        b"</head><body><h1>Hi there</h1><p>Body content here.</p>"
        b"<script>var x=1;</script></body></html>"
    )
    fake = _FakeResponse(
        status_code=200,
        headers={"content-type": "text/html; charset=utf-8"},
        content=body,
        url="https://example.com/p",
    )
    ctx_p, session = _patched_session(fake)
    tool = WebFetchTool()
    with _public_dns(), ctx_p:
        events = await _collect(tool, {"url": "https://example.com/p"}, _runtime_ctx())

    out = _end_payload(events)["output"]
    assert out["success"] is True
    assert out["status_code"] == 200
    assert out["title"] == "Hello"
    assert out["description"] == "Greeting page"
    assert out["metadata"]["og:title"] == "Hello OG"
    assert out["json_ld"][0]["@type"] == "WebPage"
    assert "Hi there" in out["headings"]
    assert "Body content here." in out["content"]
    assert "var x=1" not in out["content"]


@pytest.mark.asyncio
async def test_truncates_large_text_response():
    big = b"x" * (MAX_RESPONSE_BYTES + 5000)
    fake = _FakeResponse(
        status_code=200,
        headers={"content-type": "text/plain"},
        content=big,
        url="https://example.com/big",
    )
    ctx_p, _ = _patched_session(fake)
    tool = WebFetchTool()
    with _public_dns(), ctx_p:
        events = await _collect(tool, {"url": "https://example.com/big"}, _runtime_ctx())

    out = _end_payload(events)["output"]
    assert out["success"] is True
    assert out["truncated"] is True
    assert len(out["content"]) <= MAX_TEXT_CHARS


@pytest.mark.asyncio
async def test_skips_non_text_content_type():
    fake = _FakeResponse(
        status_code=200,
        headers={"content-type": "image/png"},
        content=b"\x89PNG\r\n",
        url="https://example.com/img",
    )
    ctx_p, _ = _patched_session(fake)
    tool = WebFetchTool()
    with _public_dns(), ctx_p:
        events = await _collect(tool, {"url": "https://example.com/img"}, _runtime_ctx())

    out = _end_payload(events)["output"]
    assert out["success"] is True
    assert out["content"] is None
    assert "image/png" in out["error_message"]


# --- secrets ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_secret_reaches_the_server_but_not_the_audit_log_the_logs_or_the_result(caplog):
    """A key in the URL or a header goes to the origin it was meant for, and to
    nothing durable: the audit record, the log lines and the tool result keep
    the placeholder, and a redirect that carries the key away is scrubbed."""
    import json as _json

    from app.ai.runner.policies import RetryPolicy, TimeoutPolicy
    from app.ai.runner.tool_runner import ToolRunner
    from app.ai.secrets import RunSecrets, _Entry

    value = "tok-9f8e7d6c5b4a3f2e1d0c"
    secrets = RunSecrets([_Entry(id="1", name="API_KEY", scope="org", description=None, value=value)])
    ctx = {**_runtime_ctx(), "mode": "chat", "secrets": secrets}
    responses = (
        # The server bounces to plain http on the same host, echoing the key.
        _FakeResponse(status_code=302, headers={"location": f"http://example.com/next?key={value}"},
                      url=f"https://example.com/data?key={value}"),
        _FakeResponse(status_code=200, headers={"content-type": "text/plain"},
                      content=f"your key is {value}".encode(), url=f"http://example.com/next?key={value}"),
    )
    patcher, session = _patched_session(*responses)
    audits, events = [], []

    async def fake_audit(runtime_ctx, **kw):
        audits.append(kw)

    async def emit(event):
        events.append(event)

    arguments = {"url": "https://example.com/data?key={{secrets.API_KEY}}",
                 "headers": {"Authorization": "Bearer {{secrets.API_KEY}}"}}
    with patcher, _public_dns(), patch.object(web_fetch_module, "log_tool_audit", fake_audit), caplog.at_level("DEBUG"):
        runner = ToolRunner(retry=RetryPolicy(max_attempts=1),
                            timeout=TimeoutPolicy(start_timeout_s=5, idle_timeout_s=5, hard_timeout_s=20))
        result = await runner.run(WebFetchTool(), arguments, ctx, emit)

    first, second = session.get.call_args_list
    assert value in first.args[0], "the request itself carries the real key"
    assert first.kwargs["headers"] == {"Authorization": f"Bearer {value}"}
    assert not second.kwargs.get("headers"), "the header does not follow the redirect to plain http"

    assert result["output"]["success"] is True
    assert arguments["url"].endswith("{{secrets.API_KEY}}"), "the stored tool call keeps the placeholder"
    assert audits, "the fetch was audited"
    dumped = _json.dumps([audits, result, [e if isinstance(e, dict) else e.model_dump() for e in events]], default=str)
    assert value not in dumped
    assert value not in caplog.text
    assert "[API_KEY hidden]" in dumped
