"""A provider that cannot be reached must say why.

The OpenAI and Anthropic SDKs report every transport failure as a bare
"Connection error.", so the connection test told an admin nothing about whether
the host failed DNS, refused the connection, or was refused by egress policy.
"""
import anthropic
import httpx
import openai
import pytest

from app.ai.llm.llm import _connection_error_text, _provider_error_message

_REQUEST = httpx.Request("POST", "https://r.openai.azure.com/openai/v1/responses")


def _sdk_connection_error(sdk_error, cause: Exception) -> Exception:
    try:
        try:
            raise cause
        except Exception as err:
            raise sdk_error(request=_REQUEST) from err
    except Exception as exc:
        return exc


@pytest.mark.parametrize("sdk_error", [openai.APIConnectionError, anthropic.APIConnectionError])
@pytest.mark.parametrize("cause", [
    httpx.ConnectError("[Errno -2] Name or service not known"),
    httpx.ConnectError("All connection attempts failed"),
])
def test_connection_error_names_its_cause(sdk_error, cause):
    exc = _sdk_connection_error(sdk_error, cause)

    text = _connection_error_text(exc)

    assert text.startswith("Connection error.")
    assert str(cause) in text
    assert _provider_error_message(exc) == text


def test_timeout_is_a_connection_error_too():
    exc = _sdk_connection_error(openai.APITimeoutError, httpx.ReadTimeout("timed out"))

    assert "timed out" in _connection_error_text(exc)


def test_connection_error_without_a_cause_is_unchanged():
    assert _connection_error_text(openai.APIConnectionError(request=_REQUEST)) == "Connection error."


def test_other_errors_are_unchanged():
    try:
        try:
            raise httpx.ConnectError("inner")
        except Exception as err:
            raise RuntimeError("boom") from err
    except RuntimeError as e:
        exc = e
    assert _connection_error_text(exc) == "boom"
