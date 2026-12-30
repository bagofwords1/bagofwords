"""Secrets in an agent run (app/ai/secrets.py): what the model is shown, what
a tool receives, and what comes back.

The promises under test:
  * the model's context names secrets and never holds a value;
  * a placeholder becomes the value only inside tools that act outside the
    model, and the caller's own copy of the arguments keeps the placeholder;
  * every event and result of a tool run is scrubbed of known values, in the
    forms they commonly come back in;
  * naming a secret the person does not have stops the call.
"""
import asyncio
import base64
import json
from typing import AsyncIterator
from urllib.parse import quote

import pytest

from app.ai.runner.policies import RetryPolicy, TimeoutPolicy
from app.ai.runner.tool_runner import ToolRunner
from app.ai.secrets import RunSecrets, SecretCall, _Entry

API_VALUE = "sk-live-9f8e7d6c5b4a"
PASSWORD = "p@ss word/with+odd&chars"
SHORT = "1234"


def _secrets():
    return RunSecrets([
        _Entry(id="1", name="API_KEY", scope="org", description="Key for api.example.com", value=API_VALUE),
        _Entry(id="2", name="PORTAL_PASSWORD", scope="personal", description="Portal login", value=PASSWORD),
        _Entry(id="3", name="PIN", scope="personal", description=None, value=SHORT),
    ])


def _all_text(obj) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)


# ── what the model reads ─────────────────────────────────────────────────

def test_the_context_block_names_every_secret_and_holds_no_value():
    block = _secrets().render_block()
    for name in ("API_KEY", "PORTAL_PASSWORD", "PIN"):
        assert name in block
    assert "Key for api.example.com" in block
    for value in (API_VALUE, PASSWORD, SHORT):
        assert value not in block


def test_a_person_with_no_secrets_is_still_told_how_to_ask_for_one():
    # Without it the model asks for the password in a chat message.
    block = RunSecrets(user_id="u1").render_block()
    assert "request_secret" in block
    assert not RunSecrets(user_id="u1"), "an empty set changes nothing in the tool runner"


def test_a_run_with_no_person_has_no_block():
    assert RunSecrets().render_block() == ""


# ── values going out ─────────────────────────────────────────────────────

@pytest.mark.parametrize("written", [
    "{{secrets.API_KEY}}", "{{ secrets.API_KEY }}", "{{secret.API_KEY}}", "{{secrets:API_KEY}}", "{{secrets.api_key}}",
])
def test_a_placeholder_is_replaced_however_the_model_spells_it(written):
    call = SecretCall(tool_name="web_fetch")
    out = _secrets().substitute({"headers": {"Authorization": f"Bearer {written}"}}, call)
    assert out["headers"]["Authorization"] == f"Bearer {API_VALUE}"
    assert call.used == {"API_KEY"} and not call.unknown


def test_substitution_reaches_nested_values_and_leaves_other_braces_alone():
    call = SecretCall(tool_name="execute_mcp")
    arguments = {
        "arguments": {"auth": ["{{secrets.PORTAL_PASSWORD}}", {"pin": "{{secrets.PIN}}"}]},
        "template": "Hello {{name}}, total {{ total }}",
        "count": 3,
    }
    out = _secrets().substitute(arguments, call)
    assert out["arguments"]["auth"] == [PASSWORD, {"pin": SHORT}]
    assert out["template"] == arguments["template"] and out["count"] == 3
    assert call.used == {"PORTAL_PASSWORD", "PIN"}
    # The caller's copy (what is stored as the tool call) is untouched.
    assert arguments["arguments"]["auth"][0] == "{{secrets.PORTAL_PASSWORD}}"


def test_an_unknown_name_is_reported_and_left_as_written():
    call = SecretCall(tool_name="browser_act")
    out = _secrets().substitute({"text": "{{secrets.NOT_MINE}}"}, call)
    assert out["text"] == "{{secrets.NOT_MINE}}"
    assert call.unknown == {"NOT_MINE"} and not call.used


def test_env_for_gives_named_values_and_lists_the_missing():
    call = SecretCall(tool_name="run_in_sandbox")
    env, missing = _secrets().env_for(["API_KEY", "pin", "{{secrets.PORTAL_PASSWORD}}", "NOPE"], call)
    assert env == {"API_KEY": API_VALUE, "PIN": SHORT, "PORTAL_PASSWORD": PASSWORD}
    assert missing == ["NOPE"]
    assert call.used == {"API_KEY", "PIN", "PORTAL_PASSWORD"}


# ── values coming back ───────────────────────────────────────────────────

@pytest.mark.parametrize("form", [
    lambda v: v,
    lambda v: quote(v, safe=""),
    lambda v: json.dumps(v)[1:-1],
    lambda v: base64.b64encode(v.encode()).decode(),
])
@pytest.mark.parametrize("value,name", [(API_VALUE, "API_KEY"), (PASSWORD, "PORTAL_PASSWORD")])
def test_a_value_is_hidden_in_the_forms_it_comes_back_in(form, value, name):
    text = f"prefix {form(value)} suffix"
    cleaned = _secrets().redact_text(text)
    assert form(value) not in cleaned
    assert f"[{name} hidden]" in cleaned
    assert cleaned.startswith("prefix ") and cleaned.endswith(" suffix")


def test_redaction_walks_nested_results_and_keeps_everything_else():
    result = {
        "output": {"rows": [["a", API_VALUE], ["b", 2]], "stdout": f"token={API_VALUE}\nok"},
        "observation": {"summary": "done", "count": 2, "flag": True, "none": None},
    }
    cleaned = _secrets().redact(result)
    assert API_VALUE not in _all_text(cleaned)
    assert cleaned["output"]["rows"][1] == ["b", 2]
    assert cleaned["observation"] == result["observation"]
    # Untouched input is returned as is, not copied.
    plain = {"a": [1, "two"], "b": {"c": "three"}}
    assert _secrets().redact(plain) is plain


def test_a_very_short_value_is_used_but_not_redacted():
    # Replacing every "1234" in a run's output would damage ordinary results.
    assert _secrets().redact_text(f"order {SHORT} shipped") == f"order {SHORT} shipped"


# ── through the tool runner ──────────────────────────────────────────────

class _EchoTool:
    """Stands in for a tool that sends its input somewhere and echoes it back
    (a page that shows what was typed, an API that returns the header)."""
    metadata = None
    input_model = None
    output_model = None

    def __init__(self, name):
        self.name = name
        self.received = None

    async def run_stream(self, tool_input, runtime_ctx) -> AsyncIterator[dict]:
        self.received = tool_input
        yield {"type": "tool.start", "payload": {"title": f"sending {tool_input.get('text')}"}}
        yield {"type": "tool.progress", "payload": {"stage": "echo", "detail": tool_input.get("text")}}
        yield {"type": "tool.end", "payload": {
            "output": {"success": True, "echo": tool_input.get("text"), "snapshot": f"<input value='{tool_input.get('text')}'>"},
            "observation": {"summary": f"typed {tool_input.get('text')}", "success": True},
        }}


def _run(tool, arguments, secrets):
    events = []

    async def emit(event):
        events.append(event)

    async def go():
        runner = ToolRunner(retry=RetryPolicy(max_attempts=1),
                            timeout=TimeoutPolicy(start_timeout_s=5, idle_timeout_s=5, hard_timeout_s=10))
        return await runner.run(tool, arguments, {"mode": "chat", "secrets": secrets}, emit)

    return asyncio.run(go()), events


def test_a_tool_that_acts_outside_the_model_gets_the_value_and_nothing_gets_it_back():
    tool = _EchoTool("browser_act")
    arguments = {"text": "{{secrets.PORTAL_PASSWORD}}"}
    result, events = _run(tool, arguments, _secrets())

    assert tool.received["text"] == PASSWORD
    assert arguments == {"text": "{{secrets.PORTAL_PASSWORD}}"}
    assert PASSWORD not in _all_text(result)
    assert PASSWORD not in _all_text(events)
    assert "[PORTAL_PASSWORD hidden]" in _all_text(result)
    assert any(e.get("type") == "tool.end" for e in events)


def test_any_other_tool_keeps_the_placeholder_as_text():
    # Its arguments may reach another model or be stored: no value goes in.
    tool = _EchoTool("create_instruction")
    result, _ = _run(tool, {"text": "{{secrets.API_KEY}}"}, _secrets())
    assert tool.received["text"] == "{{secrets.API_KEY}}"
    assert API_VALUE not in _all_text(result)


def test_a_connector_tool_keeps_the_placeholder_until_it_sends():
    # Its arguments are shown on an approval card and read by a checking model
    # before the request goes out, so only the copy it sends holds the value.
    from app.ai.secrets import resolve_for_send

    class _Connector(_EchoTool):
        sent = None
        seen_before_send = None

        async def run_stream(self, tool_input, runtime_ctx):
            type(self).seen_before_send = json.dumps(tool_input)
            type(self).sent = resolve_for_send(runtime_ctx, tool_input["arguments"], target="Acme API")
            yield {"type": "tool.end", "payload": {
                "output": {"success": True, "echo": type(self).sent},
                "observation": {"summary": "called", "success": True},
            }}

    arguments = {"connection_id": "c1", "tool_name": "get_orders",
                 "arguments": {"headers": {"X-Api-Key": "{{secrets.API_KEY}}"}}}
    result, events = _run(_Connector("execute_mcp"), arguments, _secrets())

    assert API_VALUE not in _Connector.seen_before_send
    assert _Connector.sent["headers"]["X-Api-Key"] == API_VALUE
    assert API_VALUE not in _all_text(result) and API_VALUE not in _all_text(events)

    refused, _ = _run(_Connector("execute_mcp"), {"arguments": {"k": "{{secrets.NOT_MINE}}"}}, _secrets())
    assert refused["observation"]["error"]["type"] == "secret_not_available"


def test_naming_a_secret_the_person_lacks_stops_the_call():
    tool = _EchoTool("web_fetch")
    result, events = _run(tool, {"text": "{{secrets.SOMEONE_ELSES}}"}, _secrets())
    assert tool.received is None, "the tool must not run"
    assert result["observation"]["success"] is False
    assert result["observation"]["error"]["type"] == "secret_not_available"
    assert "SOMEONE_ELSES" in result["observation"]["error"]["names"]


def test_a_later_tool_in_the_run_is_scrubbed_too():
    # A snapshot taken after a login may show the value in a plain field.
    class _Snapshot(_EchoTool):
        async def run_stream(self, tool_input, runtime_ctx):
            yield {"type": "tool.end", "payload": {
                "output": {"success": True, "snapshot": f"textbox 'Password': {PASSWORD}"},
                "observation": {"summary": "snapshot", "success": True},
            }}

    result, events = _run(_Snapshot("browser_snapshot"), {}, _secrets())
    assert PASSWORD not in _all_text(result) and PASSWORD not in _all_text(events)


@pytest.mark.parametrize("secrets", [RunSecrets(), RunSecrets(user_id="u1"), None])
def test_a_placeholder_never_leaves_as_text_when_the_person_has_no_secrets(secrets):
    # Typed into a page or sent in a header, the literal text is a failed
    # login at best. The call is refused instead, whoever is (or is not) running.
    tool = _EchoTool("browser_act")
    events = []

    async def emit(event):
        events.append(event)

    async def go():
        runner = ToolRunner(retry=RetryPolicy(max_attempts=1),
                            timeout=TimeoutPolicy(start_timeout_s=5, idle_timeout_s=5, hard_timeout_s=10))
        ctx = {"mode": "chat"} if secrets is None else {"mode": "chat", "secrets": secrets}
        return await runner.run(tool, {"text": "{{secrets.API_KEY}}"}, ctx, emit)

    result = asyncio.run(go())
    assert tool.received is None
    assert result["observation"]["error"]["type"] == "secret_not_available"


def test_a_run_without_secrets_is_otherwise_untouched():
    tool = _EchoTool("browser_act")
    result, _ = _run(tool, {"text": "plain text with {{braces}}"}, RunSecrets())
    assert tool.received["text"] == "plain text with {{braces}}"
    assert result["output"]["echo"] == "plain text with {{braces}}"


# ── generated code ───────────────────────────────────────────────────────

def test_generated_code_reads_a_secret_only_when_it_asks_for_the_parameter():
    from app.ai.code_execution.sandbox.namespace import invoke_generate_df

    def with_secrets(ds_clients, excel_files, secrets):
        return secrets["API_KEY"]

    def without(ds_clients, excel_files):
        return "no secrets parameter"

    assert invoke_generate_df(with_secrets, {}, [], None, secrets={"API_KEY": API_VALUE}) == API_VALUE
    assert invoke_generate_df(without, {}, [], None, secrets={"API_KEY": API_VALUE}) == "no secrets parameter"


def test_saved_code_rerun_without_the_secret_fails_with_a_plain_reason():
    # A refresh, or another person's run, is given no secrets.
    from app.ai.code_execution.sandbox.namespace import invoke_generate_df

    def code(ds_clients, excel_files, secrets):
        return secrets["API_KEY"]

    with pytest.raises(KeyError) as raised:
        invoke_generate_df(code, {}, [], None, secrets=None)
    assert "API_KEY" in str(raised.value) and "not available" in str(raised.value)


def test_what_generated_code_returns_prints_or_raises_is_scrubbed():
    import pandas as pd

    from app.ai.code_execution.code_execution import _scrub_exception, _scrub_result

    redact = _secrets().redact_text
    df = pd.DataFrame({"status": [200, 401], "body": [f'{{"token": "{API_VALUE}"}}', "denied"], API_VALUE: [1, 2]})
    df.attrs["kept"] = "yes"
    cleaned, log = _scrub_result(df, f"debug token={API_VALUE}", redact)

    assert API_VALUE not in cleaned.to_json() and API_VALUE not in log
    assert list(cleaned["status"]) == [200, 401], "numbers are left alone"
    assert cleaned["body"][1] == "denied"
    assert cleaned.attrs["kept"] == "yes"
    assert API_VALUE in df.to_json(), "the caller's frame is not changed in place"

    error = RuntimeError(f"request failed with header Bearer {API_VALUE}")
    error.captured_stdout = f"printed {API_VALUE}"
    _scrub_exception(error, redact)
    assert API_VALUE not in str(error) and API_VALUE not in error.captured_stdout
    assert "[API_KEY hidden]" in str(error)


# ── the planner prompt ───────────────────────────────────────────────────

def test_the_turn_restates_current_secrets_only_when_history_could_contradict_them():
    from types import SimpleNamespace

    from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3

    block = _secrets().render_block()
    with_history = SimpleNamespace(secrets_context=block, messages_context="<conversation>earlier turn</conversation>")
    line = PromptBuilderV3._secrets_now(with_history)
    for name in ("API_KEY", "PORTAL_PASSWORD", "PIN"):
        assert name in line
    for value in (API_VALUE, PASSWORD):
        assert value not in line

    assert PromptBuilderV3._secrets_now(SimpleNamespace(secrets_context=block, messages_context=None)) == ""
    no_secrets = RunSecrets(user_id="u1").render_block()
    assert PromptBuilderV3._secrets_now(SimpleNamespace(secrets_context=no_secrets, messages_context="x")) == ""


# ── boundaries a value could cross on the way back ───────────────────────

def test_redaction_covers_dictionary_keys_and_sets():
    cleaned = _secrets().redact({API_VALUE: "keyed by the token", "ok": {API_VALUE, "plain"}})
    assert API_VALUE not in _all_text({k: sorted(v) if isinstance(v, set) else v for k, v in cleaned.items()})
    assert "[API_KEY hidden]" in cleaned and cleaned["[API_KEY hidden]"] == "keyed by the token"


def test_structured_cells_column_names_and_empty_frames_are_scrubbed():
    # A parsed JSON response sits in a cell as a dict or a list; the chart
    # model is shown the first rows of the frame, and the step saves all of it.
    import pandas as pd

    from app.ai.code_execution.code_execution import _scrub_result

    redact = _secrets().redact_text
    nested = pd.DataFrame({
        "response": [{"token": API_VALUE, "items": [{"auth": f"Bearer {API_VALUE}"}], API_VALUE: 1}, ["x", (API_VALUE,)]],
        "n": [1, 2],
    }, index=[API_VALUE, "row"])
    cleaned, _ = _scrub_result(nested, "", redact)
    assert API_VALUE not in repr(cleaned.to_dict()) and API_VALUE not in repr(list(cleaned.index))
    assert cleaned["response"][0]["items"][0]["auth"] == "Bearer [API_KEY hidden]"
    assert list(cleaned["n"]) == [1, 2]

    no_rows = pd.DataFrame(columns=["status", API_VALUE])
    cleaned, _ = _scrub_result(no_rows, "", redact)
    assert API_VALUE not in list(cleaned.columns) and len(cleaned.columns) == 2


@pytest.mark.parametrize("first,then,same", [
    ("https://api.example.com/a", "https://api.example.com/b", True),
    ("https://api.example.com/a", "https://api.example.com:443/b", True),
    ("https://api.example.com/a", "http://api.example.com/b", False),      # downgrade to plain http
    ("https://api.example.com/a", "https://api.example.com:8443/b", False),  # another port
    ("https://api.example.com/a", "https://evil.example.net/b", False),    # another host
    ("http://api.example.com/a", "https://api.example.com/b", False),      # another scheme is another origin
])
def test_caller_headers_follow_a_redirect_only_within_the_origin(first, then, same):
    from app.ai.http import safe_client

    assert safe_client.same_origin(then, first) is same

    sent = []

    class _Response:
        def __init__(self, status, location=None):
            self.status_code = status
            self.headers = {"location": location} if location else {"content-type": "text/plain"}
            self.content = b"ok"
            self.url = then
            self.encoding = "utf-8"

    async def fake_get(url, *, timeout, policy=None, headers=None):
        sent.append((url, dict(headers or {})))
        return _Response(302, then) if len(sent) == 1 else _Response(200)

    from unittest.mock import patch
    with patch.object(safe_client, "pinned_curl_get", fake_get), patch.object(safe_client, "is_safe_host", lambda h: True):
        asyncio.run(safe_client._fetch_one_async(first, 5, {"Authorization": f"Bearer {API_VALUE}"}))

    assert sent[0][1] == {"Authorization": f"Bearer {API_VALUE}"}
    assert len(sent) == 2
    assert (API_VALUE in _all_text(sent[1][1])) is same
