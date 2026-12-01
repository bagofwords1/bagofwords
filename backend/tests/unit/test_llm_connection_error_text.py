"""A provider that cannot be reached must tell the admin why — and only the admin.

The OpenAI and Anthropic SDKs report every transport failure as a bare
"Connection error.", so the connection test told an admin nothing about whether
the host failed DNS, refused the connection, or was refused by egress policy.
That cause can name an internal host and the egress rule that refused it, so it
belongs in the admin's connection test, not in errors that reach chat users.
"""
import types

import anthropic
import httpx
import openai
import pytest

from app.ai.llm.llm import LLM, _connection_cause, _provider_error_message

_REQUEST = httpx.Request("POST", "https://r.openai.azure.com/openai/v1/responses")
_CAUSE = "Refusing to connect to 'aoai.internal.corp': private address"


def _sdk_connection_error(sdk_error, cause: Exception) -> Exception:
    try:
        try:
            raise cause
        except Exception as err:
            raise sdk_error(request=_REQUEST) from err
    except Exception as exc:
        return exc


@pytest.mark.parametrize("sdk_error", [openai.APIConnectionError, anthropic.APIConnectionError, openai.APITimeoutError])
@pytest.mark.parametrize("cause", [
    httpx.ConnectError("[Errno -2] Name or service not known"),
    httpx.ConnectError("All connection attempts failed"),
])
def test_an_sdk_connection_error_names_its_cause(sdk_error, cause):
    exc = _sdk_connection_error(sdk_error, cause)

    assert str(cause) in _connection_cause(exc)
    assert str(cause) in _provider_error_message(exc)


def test_the_cause_is_found_below_a_wrapping_error():
    try:
        try:
            raise _sdk_connection_error(openai.APIConnectionError, httpx.ConnectError(_CAUSE))
        except Exception as err:
            raise RuntimeError("LLM streaming failed: Connection error.") from err
    except RuntimeError as exc:
        wrapped = exc

    assert _CAUSE in _connection_cause(wrapped)


def test_other_errors_add_nothing():
    try:
        try:
            raise httpx.ConnectError("inner")
        except Exception as err:
            raise RuntimeError("boom") from err
    except RuntimeError as exc:
        assert _connection_cause(exc) == ""
    assert _connection_cause(openai.APIConnectionError(request=_REQUEST)) == ""


def _unreachable_llm() -> LLM:
    provider = types.SimpleNamespace(
        id="p1", provider_type="custom",
        additional_config={"base_url": "https://aoai.internal.corp/v1"},
        decrypt_credentials=lambda: ("k", None),
    )
    llm = LLM(types.SimpleNamespace(model_id="gpt-4o", provider=provider, organization_id=None, config={}))

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(_CAUSE, request=request)

    llm.client.async_client = llm.client.async_client.with_options(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)), max_retries=0)
    return llm


@pytest.mark.asyncio
async def test_connection_test_tells_the_admin_the_cause():
    result = await _unreachable_llm().test_connection()

    assert result["success"] is False
    assert _CAUSE in result["message"]


@pytest.mark.asyncio
async def test_a_chat_stream_error_does_not_carry_the_cause():
    with pytest.raises(RuntimeError) as failure:
        async for _ in _unreachable_llm().inference_stream("hi", should_record=False):
            pass

    assert "Connection error." in str(failure.value)
    assert "aoai.internal.corp" not in str(failure.value)
