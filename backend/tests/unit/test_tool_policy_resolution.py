"""Unit tests for MCP tool policy normalization + layered resolution."""

import pytest

from app.services.tool_policy_service import (
    TOOL_POLICY_ALLOW,
    TOOL_POLICY_ASK,
    TOOL_POLICY_AUTO,
    TOOL_POLICY_DENY,
    ToolPolicyService,
    normalize_tool_policy,
    resolve_effective_policy,
)


class TestNormalizeToolPolicy:
    @pytest.mark.parametrize("value,expected", [
        ("allow", TOOL_POLICY_ALLOW),
        ("ask", TOOL_POLICY_ASK),
        ("deny", TOOL_POLICY_DENY),
        ("auto", TOOL_POLICY_AUTO),
        ("ALLOW", TOOL_POLICY_ALLOW),
        (" ask ", TOOL_POLICY_ASK),
    ])
    def test_valid_values_pass_through(self, value, expected):
        assert normalize_tool_policy(value) == expected

    def test_legacy_confirm_maps_to_ask(self):
        assert normalize_tool_policy("confirm") == TOOL_POLICY_ASK
        assert normalize_tool_policy("CONFIRM") == TOOL_POLICY_ASK

    @pytest.mark.parametrize("value", [None, "", "yolo", "block", "42"])
    def test_unknown_values_fall_back_to_default(self, value):
        assert normalize_tool_policy(value) == TOOL_POLICY_ALLOW
        assert normalize_tool_policy(value, default=None) is None


class TestResolveEffectivePolicy:
    def test_user_preference_wins_over_admin_policy(self):
        assert resolve_effective_policy("allow", "deny") == TOOL_POLICY_DENY
        assert resolve_effective_policy("allow", "ask") == TOOL_POLICY_ASK
        assert resolve_effective_policy("ask", "allow") == TOOL_POLICY_ALLOW
        assert resolve_effective_policy("ask", "auto") == TOOL_POLICY_AUTO
        assert resolve_effective_policy("auto", "deny") == TOOL_POLICY_DENY

    def test_admin_deny_is_absolute(self):
        for user_policy in ("allow", "ask", "auto", "deny", None):
            assert resolve_effective_policy("deny", user_policy) == TOOL_POLICY_DENY

    def test_no_user_preference_inherits_admin_policy(self):
        assert resolve_effective_policy("allow", None) == TOOL_POLICY_ALLOW
        assert resolve_effective_policy("ask", None) == TOOL_POLICY_ASK
        assert resolve_effective_policy("auto", None) == TOOL_POLICY_AUTO

    def test_legacy_confirm_resolves_as_ask(self):
        assert resolve_effective_policy("confirm", None) == TOOL_POLICY_ASK
        assert resolve_effective_policy("allow", "confirm") == TOOL_POLICY_ASK

    def test_garbage_admin_policy_fails_open_to_allow_but_user_still_applies(self):
        # Unknown stored values must not crash resolution.
        assert resolve_effective_policy("bogus", None) == TOOL_POLICY_ALLOW
        assert resolve_effective_policy("bogus", "deny") == TOOL_POLICY_DENY


class _FakeToolExecution:
    tool_name = "execute_mcp"

    def __init__(self, result_json=None, arguments_json=None, status="success"):
        self.result_json = result_json or {}
        self.arguments_json = arguments_json or {}
        self.status = status


class TestExecuteMcpDigestUserAction:
    """The planner's conversation digest must record the user's decision on
    'ask' approvals (and auto verdicts / admin deny blocks) so later turns
    don't re-attempt calls the user already settled."""

    def _digest(self, rj, args=None):
        from app.ai.context.builders.message_context_builder import _digest_execute_mcp
        return _digest_execute_mcp(_FakeToolExecution(result_json=rj, arguments_json=args or {
            "tool_name": "create_item", "arguments": {"board_id": 1},
        }))

    def test_user_decline_once_is_digested_turn_scoped(self):
        # Deny ONCE must not read as a standing ban: the absolute "do not
        # retry" wording made the planner refuse the tool forever, even when
        # the user explicitly asked for it on a later turn.
        d = self._digest({"success": False, "error_message": "declined",
                          "blocked_by_policy": "ask",
                          "approval": {"approved": False, "remember": False, "timed_out": False}})
        assert "declined this call" in d
        assert "deny once" in d
        assert "explicitly asks for it again" in d
        assert "USER DECLINED" not in d

    def test_remembered_decisions_are_digested(self):
        d = self._digest({"success": True,
                          "approval": {"approved": True, "remember": True, "timed_out": False}})
        assert "user approved" in d
        assert "always allow" in d
        d = self._digest({"success": False, "blocked_by_policy": "ask",
                          "approval": {"approved": False, "remember": True, "timed_out": False}})
        assert "always deny" in d
        assert "do not retry" in d

    def test_model_title_is_digested(self):
        d = self._digest(
            {"success": True, "content_type": "json"},
            args={"tool_name": "create_item", "arguments": {"board_id": 1},
                  "title": "Creating the NBA report item"},
        )
        assert d.startswith("Creating the NBA report item")
        assert "called: create_item" in d

    def test_timeout_is_digested(self):
        d = self._digest({"success": False, "blocked_by_policy": "ask",
                          "approval": {"approved": False, "remember": False, "timed_out": True}})
        assert "timed out" in d

    def test_auto_verdict_and_admin_deny_are_digested(self):
        d = self._digest({"success": False, "blocked_by_policy": "auto",
                          "policy_verdict": {"approved": False, "reason": "destructive"}})
        assert "auto policy review declined" in d
        assert "destructive" in d
        d = self._digest({"success": False, "blocked_by_policy": "deny",
                          "error_message": "denied by policy"})
        assert "blocked by admin policy" in d

    def test_plain_success_has_no_policy_noise(self):
        d = self._digest({"success": True, "content_type": "json"})
        assert "USER" not in d and "policy" not in d


class _FakeCompletion:
    def __init__(self, scheduled_prompt_id=None):
        self.scheduled_prompt_id = scheduled_prompt_id


class _FakeUser:
    id = "u1"


class TestIsInteractiveRun:
    def _ctx(self, **overrides):
        ctx = {
            "user": _FakeUser(),
            "is_eval_run": False,
            "platform": None,
            "head_completion": _FakeCompletion(),
        }
        ctx.update(overrides)
        return ctx

    def test_web_run_with_user_is_interactive(self):
        assert ToolPolicyService.is_interactive_run(self._ctx()) is True

    def test_eval_run_is_not_interactive(self):
        assert ToolPolicyService.is_interactive_run(self._ctx(is_eval_run=True)) is False

    def test_platform_run_is_not_interactive(self):
        for platform in ("slack", "teams", "email"):
            assert ToolPolicyService.is_interactive_run(self._ctx(platform=platform)) is False

    def test_missing_user_is_not_interactive(self):
        assert ToolPolicyService.is_interactive_run(self._ctx(user=None)) is False

    def test_scheduled_run_is_not_interactive(self):
        ctx = self._ctx(head_completion=_FakeCompletion(scheduled_prompt_id="sp1"))
        assert ToolPolicyService.is_interactive_run(ctx) is False


# ── which tools the org switch governs, and why a tool is unavailable ───────

def _org(mcp_tools):
    from types import SimpleNamespace
    values = {} if mcp_tools is None else {"enable_mcp_tools": SimpleNamespace(value=mcp_tools)}
    return SimpleNamespace(get_config=lambda key: values.get(key))


@pytest.mark.parametrize("conn_type, gated", [
    ("mcp", True), ("custom_api", True),
    # Built-in connector actions and remote servers are not external tool
    # providers: the "MCP & Custom API Tools" switch does not govern them.
    ("outlook_mail", False), ("teams_messages", False), ("exchange_onprem", False), ("gitlab", False),
    ("remote_ssh", False), ("remote_smb", False),
])
@pytest.mark.parametrize("switch", [True, False, None])
def test_the_mcp_switch_governs_external_tool_providers_only(conn_type, gated, switch):
    from app.services.tool_availability import connection_type_enabled, offered_connection_types

    settings = _org(switch)
    expected = not (gated and switch is False)
    assert connection_type_enabled(conn_type, settings) is expected
    assert (conn_type in offered_connection_types(settings)) is expected
    # No settings at all reads as the schema default: on.
    assert connection_type_enabled(conn_type, None) is True


def _tool(**kw):
    from types import SimpleNamespace
    return SimpleNamespace(**{"name": "send_email", "is_enabled": True, "policy": "ask", "policy_locked": False,
                              "metadata_json": {}, "effect": "external", **kw})


def _overlay(**kw):
    from types import SimpleNamespace
    return SimpleNamespace(**{"is_enabled": True, "policy": "ask", **kw})


def _conn(conn_type="outlook_mail", **kw):
    from types import SimpleNamespace
    return SimpleNamespace(**{"type": conn_type, "is_active": True, "deleted_at": None, "config": {}, **kw})


@pytest.mark.parametrize("case, expected", [
    # Each layer that can switch a tool off is named, most fundamental first.
    (dict(tool=_tool(), conn=_conn("mcp"), settings=_org(False)), "org_mcp_disabled"),
    (dict(tool=_tool(), conn=_conn("outlook_mail"), settings=_org(False)), None),
    (dict(tool=_tool(), conn=_conn(is_active=False)), "connection_inactive"),
    (dict(tool=_tool(name="execute_shell", effect=None), conn=_conn("remote_ssh", config={"enable_shell": False})),
     "shell_disabled"),
    (dict(tool=_tool(metadata_json={"stale": True})), "retired"),
    (dict(tool=_tool(is_enabled=False)), "disabled_on_connection"),
    (dict(tool=_tool(), overlay=_overlay(is_enabled=False)), "disabled_for_agent"),
    (dict(tool=_tool(policy="deny")), "denied_on_connection"),
    (dict(tool=_tool(), overlay=_overlay(policy="deny")), "denied_for_agent"),
    (dict(tool=_tool(), user_policy="deny"), "denied_by_user"),
    # The first blocking layer wins: off on the connection hides the user's own deny.
    (dict(tool=_tool(is_enabled=False), user_policy="deny"), "disabled_on_connection"),
    (dict(tool=_tool(), overlay=_overlay(policy="allow"), user_policy="ask"), None),
])
def test_an_unavailable_tool_names_the_layer_that_switched_it_off(case, expected):
    from app.services.tool_availability import UNAVAILABLE_REASONS, unavailable_reason

    reason = unavailable_reason(
        case["tool"], case.get("conn", _conn()), organization_settings=case.get("settings"),
        overlay=case.get("overlay"), user_policy=case.get("user_policy"), agent_scoped=True,
    )
    assert reason == expected
    assert reason is None or reason in UNAVAILABLE_REASONS


def test_the_connection_tools_tab_reports_connection_layers_only():
    from app.services.tool_availability import unavailable_reason

    # An agent's rule or a personal preference is not the connection's business.
    assert unavailable_reason(_tool(), _conn(), overlay=_overlay(is_enabled=False), user_policy="deny") is None
    assert unavailable_reason(_tool(policy="deny"), _conn()) == "denied_on_connection"


@pytest.mark.parametrize("effect, stored, applied", [
    # An "allow" stored on a destructive tool (an old row, an Always-allow
    # click) never runs silently; auto is kept and limited at call time.
    ("destructive", "allow", "ask"), ("destructive", "auto", "auto"), ("destructive", "deny", "deny"),
    ("external", "auto", "auto"), ("external", "allow", "allow"),
    (None, "auto", "auto"), ("read", "allow", "allow"),
])
def test_the_effect_limits_the_policy_a_call_gets(effect, stored, applied):
    from types import SimpleNamespace
    from app.services.tool_policy_service import clamp_to_effect

    assert clamp_to_effect(SimpleNamespace(effect=effect), stored) == applied
