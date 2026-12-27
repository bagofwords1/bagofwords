"""Outlook and Teams write actions against a fake Microsoft 365.

The Graph boundary is faked (``tests/mocks/fake_microsoft365.py``, which
enforces delegated scopes the way Graph does); the clients run for real.
Contracts:

- each action sends exactly the Graph write it names, once;
- a token that lacks the action's scope is refused before anything is sent,
  with a message naming the missing permission;
- Teams posts honour the connection's allowed-channel list;
- every action declares an effect, and the effect sets its safe defaults.
"""
import httpx
import pytest

from app.data_sources.clients.connector_actions import (
    ALLOWED_POLICIES, EFFECT_DEFAULTS, EFFECTS, effect_from_hints, missing_scopes,
)
from app.data_sources.clients.graph_mail_client import GraphMailClient
from app.data_sources.clients.graph_teams_client import GraphTeamsClient
from tests.mocks.fake_microsoft365 import FakeM365, make_token

pytestmark = pytest.mark.unit


def _client(cls, fake, scopes, **kw):
    c = cls(access_token=make_token(scopes), **kw)
    c._user_token_provided = True
    c._http = httpx.Client(transport=httpx.MockTransport(fake))
    return c


@pytest.fixture
def fake():
    return FakeM365()


def _inbox_ids(fake):
    return [m["id"] for m in fake.messages.values() if m["parentFolderId"] == "fld-inbox"]


def test_flag_and_mark_read_send_one_patch(fake):
    c = _client(GraphMailClient, fake, ["Mail.ReadWrite"])
    mid = _inbox_ids(fake)[0]
    r = c.call_tool("flag_email", {"message_id": mid, "flag": "flagged", "is_read": True})
    assert r["success"], r
    assert fake.writes == [{"op": "update", "id": mid, "changes": {"flag": {"flagStatus": "flagged"}, "isRead": True}}]
    assert fake.messages[mid]["flag"]["flagStatus"] == "flagged" and fake.messages[mid]["isRead"] is True


@pytest.mark.parametrize("destination, folder_id", [("archive", "fld-archive"), ("Inbox/Invoices", "fld-invoices"),
                                                    ("Invoices", "fld-invoices")])
def test_move_resolves_the_folder_and_returns_the_new_id(fake, destination, folder_id):
    c = _client(GraphMailClient, fake, ["Mail.ReadWrite"])
    mid = _inbox_ids(fake)[0]
    r = c.call_tool("move_email", {"message_id": mid, "destination": destination})
    assert r["success"], r
    new_id = r["data"]["new_message_id"]
    assert new_id and new_id != mid and fake.messages[new_id]["parentFolderId"] == folder_id
    assert [w["op"] for w in fake.writes] == ["move"]


def test_draft_then_send_needs_both_scopes_and_sends_once(fake):
    c = _client(GraphMailClient, fake, ["Mail.ReadWrite", "Mail.Send"])
    mid = _inbox_ids(fake)[0]
    d = c.call_tool("create_draft", {"mode": "reply", "reply_to_message_id": mid, "body": "Paid on Friday."})
    assert d["success"] and d["data"]["sent"] is False, d
    s = c.call_tool("send_email", {"draft_id": d["data"]["draft_id"]})
    assert s["success"], s
    assert [w["op"] for w in fake.writes] == ["createReply", "send_draft"]


def test_send_new_message_uses_sendmail(fake):
    c = _client(GraphMailClient, fake, ["Mail.Send"])
    r = c.call_tool("send_email", {"to": ["lee@contoso.test"], "subject": "Hi", "body": "Hello"})
    assert r["success"], r
    assert fake.writes == [{"op": "send_mail", "subject": "Hi", "to": ["lee@contoso.test"]}]


@pytest.mark.parametrize("tool, args, granted, missing", [
    ("send_email", {"to": ["x@y.test"], "subject": "s", "body": "b"}, ["Mail.Read", "Mail.ReadWrite"], "Mail.Send"),
    ("flag_email", {"message_id": "any", "flag": "flagged"}, ["Mail.Read"], "Mail.ReadWrite"),
    ("move_email", {"message_id": "any", "destination": "archive"}, ["Mail.Read", "Mail.Send"], "Mail.ReadWrite"),
])
def test_a_token_without_the_scope_is_refused_before_anything_is_sent(fake, tool, args, granted, missing):
    c = _client(GraphMailClient, fake, granted)
    r = c.call_tool(tool, args)
    assert r["success"] is False and missing in r["error"], r
    assert fake.writes == []


def test_a_graph_403_is_reported_not_retried(fake):
    # A token whose claims cannot be read: permissions unknown, so the call is
    # sent; Graph's 403 comes back as the answer, after exactly one attempt.
    c = GraphMailClient(access_token="opaque-token")
    c._user_token_provided = True
    c._http = httpx.Client(transport=httpx.MockTransport(fake))
    r = c.call_tool("send_email", {"to": ["a@b.test"], "subject": "s", "body": "b"})
    assert r["success"] is False and "403" in r["error"], r
    assert sum(1 for x in fake.requests if "sendMail" in x) == 1


def test_teams_post_and_reply_go_to_the_resolved_channel(fake):
    c = _client(GraphTeamsClient, fake, ["ChannelMessage.Send", "Team.ReadBasic.All", "Channel.ReadBasic.All", "Chat.Read"])
    r = c.call_tool("post_message", {"channel": "Alerts", "text": "Closed 3 false positives."})
    assert r["success"], r
    root = fake.channel_posts["chan-alerts"][0]["id"]
    r2 = c.call_tool("post_message", {"channel": "SOC › Alerts", "text": "Details in thread", "reply_to_message_id": root})
    assert r2["success"], r2
    assert [(w["op"], w["channel"], w["reply_to"]) for w in fake.writes] == [
        ("channel_post", "Alerts", None), ("channel_post", "Alerts", root)]


def test_teams_posts_only_to_allowed_channels(fake):
    c = _client(GraphTeamsClient, fake, ["ChannelMessage.Send"], allowed_post_channels="Alerts")
    assert c.call_tool("post_message", {"channel": "Alerts", "text": "ok"})["success"]
    r = c.call_tool("post_message", {"channel": "General", "text": "nope"})
    assert r["success"] is False and "not allowed" in r["error"], r
    assert [w["channel"] for w in fake.writes] == ["Alerts"]


def test_teams_chat_message_and_wrong_kind(fake):
    c = _client(GraphTeamsClient, fake, ["ChatMessage.Send", "ChannelMessage.Send"])
    assert c.call_tool("send_chat_message", {"chat": "Lee Ops", "text": "ping"})["success"]
    wrong = c.call_tool("send_chat_message", {"chat": "Alerts", "text": "x"})
    assert wrong["success"] is False
    assert [w["op"] for w in fake.writes] == ["chat_message"]


def test_teams_post_without_scope_is_refused(fake):
    c = _client(GraphTeamsClient, fake, ["Chat.Read"])
    r = c.call_tool("post_message", {"channel": "Alerts", "text": "x"})
    assert r["success"] is False and "ChannelMessage.Send" in r["error"]
    assert fake.writes == []


@pytest.mark.parametrize("cls", [GraphMailClient, GraphTeamsClient])
def test_every_action_declares_an_effect_and_a_scope(cls):
    assert cls.actions
    for a in cls.actions:
        assert a.effect in EFFECTS
        assert a.required_scopes, a.name
        # Every built-in action needs a permission beyond the connector's own
        # sign-in, so none starts on: turning it on is what asks for it.
        assert a.defaults()[0] is False, a.name
        assert a.input_schema.get("type") == "object"
        assert isinstance(a.preview({}), str)


def test_effect_defaults_never_start_a_write_on_and_limit_policies():
    for effect in ("modify", "external", "destructive"):
        enabled, policy = EFFECT_DEFAULTS[effect]
        assert enabled is False and policy in ALLOWED_POLICIES[effect]
    assert "allow" not in ALLOWED_POLICIES["destructive"]


@pytest.mark.parametrize("effect, allowed", [
    ("read", {"allow", "ask", "auto", "deny"}),
    ("modify", {"allow", "ask", "auto", "deny"}),
    # Auto is open to external actions: the judge approves only what the user
    # asked for and puts the rest to them.
    ("external", {"allow", "ask", "auto", "deny"}),
    # Destructive: never silent. Auto may refuse or escalate, never approve.
    ("destructive", {"ask", "auto", "deny"}),
])
def test_the_permission_matrix_by_effect(effect, allowed):
    assert set(ALLOWED_POLICIES[effect]) == allowed


def _shell(shell_policy=None):
    cfg = {} if shell_policy is None else {"shell_policy": shell_policy}
    return {"type": "remote_ssh", "config": cfg}


@pytest.mark.parametrize("tool, connection, floor, expected", [
    # Every surface asks this one function, so the lists agree everywhere.
    (dict(effect="external", name="send_email"), {"type": "outlook_mail"}, None, ["allow", "ask", "auto", "deny"]),
    (dict(effect="destructive", name="cancel_calendar_event"), {"type": "outlook_mail"}, None, ["ask", "auto", "deny"]),
    (dict(effect=None, name="search"), {"type": "mcp"}, None, ["allow", "ask", "auto", "deny"]),
    # Remote shell: no per-tool auto; a strict server asks for every command.
    (dict(effect=None, name="execute_shell"), _shell(), None, ["allow", "ask", "deny"]),
    (dict(effect=None, name="execute_shell"), _shell("strict"), None, ["ask", "deny"]),
    (dict(effect=None, name="read_file"), _shell("strict"), None, ["allow", "ask", "auto", "deny"]),
    # A locked connection policy is a floor: only as strict or stricter.
    (dict(effect="modify", name="flag_email"), {"type": "outlook_mail"}, "ask", ["ask", "deny"]),
    (dict(effect="modify", name="flag_email"), {"type": "outlook_mail"}, "auto", ["ask", "auto", "deny"]),
    (dict(effect="modify", name="flag_email"), {"type": "outlook_mail"}, "deny", ["deny"]),
])
def test_policy_options_are_one_rule_set(tool, connection, floor, expected):
    from types import SimpleNamespace
    from app.services.tool_policy_service import policy_not_allowed_for, policy_options

    row = SimpleNamespace(**tool)
    options = policy_options(row, connection, min_strictness=floor)
    assert options == expected
    # Whatever is offered is accepted by the validation the API applies.
    assert all(policy_not_allowed_for(row, p) is None for p in options)


class _Lost(httpx.MockTransport):
    """Graph receives the request, then the answer never arrives."""

    def __init__(self, fake, exc):
        self.fake, self.exc = fake, exc
        super().__init__(self._handle)

    def _handle(self, request):
        response = self.fake(request)
        if request.method != "GET":
            raise self.exc("no answer", request=request)
        return response


@pytest.mark.parametrize("exc", [httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ReadError])
def test_a_write_whose_answer_is_lost_is_reported_as_unknown_not_failed(fake, exc):
    """The provider got the send; the client must not call it a plain failure
    (which reads as "try again" and sends the mail twice)."""
    mail = _client(GraphMailClient, fake, ["Mail.Read", "Mail.Send"])
    mail._http = httpx.Client(transport=_Lost(fake, exc))
    result = mail.call_tool("send_email", {"to": ["dana@contoso.example"], "subject": "Q3", "body": "numbers"})
    assert result["success"] is False and result["error_code"] == "delivery_unknown"
    assert len(fake.writes) == 1, "the request reached Microsoft exactly once"


def test_a_request_that_never_left_is_an_ordinary_failure(fake):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    mail = _client(GraphMailClient, fake, ["Mail.Read", "Mail.Send"])
    mail._http = httpx.Client(transport=httpx.MockTransport(refuse))
    result = mail.call_tool("send_email", {"to": ["dana@contoso.example"], "subject": "Q3", "body": "numbers"})
    assert result["success"] is False and result.get("error_code") != "delivery_unknown"
    assert fake.writes == []


def test_a_lost_answer_to_a_read_is_not_marked_unknown(fake):
    mail = _client(GraphMailClient, fake, ["Mail.Read", "Calendars.Read"])

    def lost(request):
        raise httpx.ReadTimeout("slow", request=request)

    mail._http = httpx.Client(transport=httpx.MockTransport(lost))
    result = mail.call_tool("list_calendar_events", {})
    assert result["success"] is False and result.get("error_code") != "delivery_unknown"


def test_a_missing_permission_has_its_own_error_code(fake):
    from app.errors.capability import classify_result

    mail = _client(GraphMailClient, fake, ["Mail.Read"])
    result = mail.call_tool("send_email", {"to": ["dana@contoso.example"], "subject": "Q3", "body": "numbers"})
    assert result["success"] is False and result["error_code"] == "missing_scopes"
    assert result["missing_scopes"] == ["Mail.Send"]
    assert classify_result(result) == "missing_scopes"
    assert fake.writes == []


@pytest.mark.parametrize("hints, effect", [
    ({"readOnlyHint": True}, "read"), ({"destructiveHint": True}, "destructive"),
    ({"openWorldHint": True}, "external"), ({"readOnlyHint": False}, "modify"), ({}, None),
])
def test_mcp_effect_from_annotations(hints, effect):
    assert effect_from_hints({"annotations": hints}) == effect


def test_missing_scopes_accepts_any_alternative():
    post = GraphTeamsClient.action_by_name("post_message")
    assert missing_scopes(post, {"Group.ReadWrite.All"}) == []
    assert missing_scopes(post, {"Chat.Read"}) == ["ChannelMessage.Send"]
    assert missing_scopes(post, None) == []


@pytest.mark.parametrize("mode", ["new", "reply", "reply_all", "forward"])
def test_cc_reaches_the_draft_in_every_mode(fake, mode):
    c = _client(GraphMailClient, fake, ["Mail.ReadWrite"])
    args = {"mode": mode, "body": "FYI", "cc": ["finance@contoso.test", "lee@contoso.test"]}
    if mode == "new":
        args.update(to=["billing@vendor.test"], subject="Invoice")
    else:
        args["reply_to_message_id"] = _inbox_ids(fake)[0]
    if mode == "forward":
        args["to"] = ["auditor@contoso.test"]
    r = c.call_tool("create_draft", args)
    assert r["success"], r
    draft = fake.messages[r["data"]["draft_id"]]
    assert sorted(x["emailAddress"]["address"] for x in draft.get("ccRecipients") or []) == [
        "finance@contoso.test", "lee@contoso.test"]
