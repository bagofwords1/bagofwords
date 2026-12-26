"""A failed MCP connection test always tells the user what went wrong.

Contract (McpClient._unwrap_exception / _atest_connection):
  * an exception with text is shown as that text (unchanged behavior);
  * an exception with no text (timeouts, dropped connections) is shown by its
    type name, with the first message found down its cause chain, or a
    "did not respond in time" hint for timeouts: never an empty message;
  * the same holds when the exception arrives inside an ExceptionGroup, which
    is how the MCP SDK's task groups surface transport errors;
  * the failure is logged with its traceback.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging

import httpx
import pytest

from app.data_sources.clients.mcp_client import McpClient

PREFIX = "Failed to connect to MCP server: "


def _chained(outer: BaseException, cause: BaseException) -> BaseException:
    try:
        try:
            raise cause
        except BaseException as c:
            raise outer from c
    except BaseException as e:
        return e


@pytest.mark.parametrize(
    "exc, expected",
    [
        (httpx.ConnectTimeout(""), "ConnectTimeout (the server did not respond in time"),
        (httpx.ReadTimeout(""), "ReadTimeout (the server did not respond in time"),
        (TimeoutError(), "TimeoutError (the server did not respond in time"),
        (httpx.RemoteProtocolError(""), "RemoteProtocolError"),
        (_chained(httpx.ConnectError(""), OSError("[Errno 111] Connection refused")),
         "ConnectError: [Errno 111] Connection refused"),
        (BaseExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectTimeout("")]),
         "ConnectTimeout (the server did not respond in time"),
        (httpx.ConnectError("All connection attempts failed"), "All connection attempts failed"),
    ],
)
def test_message_is_never_blank(exc, expected):
    msg = McpClient._unwrap_exception(exc)
    assert msg.strip()
    assert msg.startswith(expected)


def test_connection_test_reports_and_logs_a_textless_failure(monkeypatch, caplog):
    client = McpClient(server_url="https://mcp.example.invalid/mcp")

    @contextlib.asynccontextmanager
    async def _failing():
        raise BaseExceptionGroup("unhandled errors in a TaskGroup", [httpx.ConnectTimeout("")])
        yield  # pragma: no cover

    monkeypatch.setattr(client, "_connect", _failing)
    with caplog.at_level(logging.WARNING, logger="app.data_sources.clients.mcp_client"):
        res = asyncio.run(client._atest_connection())

    assert res["success"] is False
    assert res["message"].startswith(PREFIX)
    assert res["message"][len(PREFIX):].startswith("ConnectTimeout")
    assert any(r.exc_info for r in caplog.records)
