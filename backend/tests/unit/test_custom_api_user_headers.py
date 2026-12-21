"""User headers on Custom API connections (``config.header_injection``).

A Custom API connection can send the signed-in user's identity as HTTP
headers, with the same whitelisted source grammar an MCP connection uses.
Promised here:

  * the resolved plan keeps the user's identity apart from static headers;
  * the identity is header-safe on the way out (line breaks, non-ASCII);
  * composed with the client, each user gets their own value and a model
    argument cannot stand in for it;
  * a malformed rule is rejected before it is saved.
"""

import pytest
from unittest.mock import MagicMock, patch

from app.data_sources.clients.custom_api_client import CustomApiClient
from app.services.mcp_context_injection import (
    IdentityContext,
    build_plan,
    identity_header_overrides,
    validate_header_forwarding,
)


def _ctx(**kw):
    base = dict(
        email="dana@example.com", name="Dana Levi", user_id="usr_1", role="member",
        attributes={"department": "Finance"},
    )
    base.update(kw)
    return IdentityContext(**base)


CONFIG = {
    "base_url": "https://api.example.com",
    "headers": {"X-Tenant": "acme"},
    "header_injection": [
        {"header": "X-User-Email", "source": "user.email"},
        {"header": "X-Dept", "source": "membership.attr:department"},
        {"header": "X-Actor", "source": "static:bow/{user.id}"},
    ],
}


def test_plan_separates_identity_from_static_headers():
    plan = build_plan(CONFIG, _ctx())
    assert plan.identity_headers == {
        "X-User-Email": "dana@example.com",
        "X-Dept": "Finance",
        "X-Actor": "bow/usr_1",
    }
    assert "X-Tenant" not in plan.identity_headers
    # The merged view (what an MCP client is given) still carries both.
    assert plan.headers["X-Tenant"] == "acme"
    assert plan.headers["X-User-Email"] == "dana@example.com"


def test_rule_that_resolves_empty_sends_no_header():
    plan = build_plan(CONFIG, _ctx(attributes={}))
    assert "X-Dept" not in identity_header_overrides(plan)
    assert "X-User-Email" in identity_header_overrides(plan)


def test_no_rules_means_no_identity_headers():
    plan = build_plan({"headers": {"X-Tenant": "acme"}}, _ctx())
    assert identity_header_overrides(plan) == {}
    assert identity_header_overrides(None) == {}


@pytest.mark.parametrize("name", ["Zoë Müller", "דנה לוי", "Dana\r\nX-Admin: 1"])
def test_identity_values_are_header_safe(name):
    config = {"header_injection": [{"header": "X-User-Name", "source": "user.name"}]}
    value = identity_header_overrides(build_plan(config, _ctx(name=name)))["X-User-Name"]
    assert value
    assert value.isascii()
    assert "\r" not in value and "\n" not in value


def _sent(config, ctx, arguments=None, endpoint_params=None):
    """What the API receives for one tool call by ``ctx``'s user."""
    plan = build_plan(config, ctx)
    client = CustomApiClient(
        base_url=config.get("base_url", "https://api.example.com"),
        headers=plan.headers,
        identity_headers=identity_header_overrides(plan),
        endpoints=[{"name": "orders", "method": "GET", "path": "/orders",
                    "parameters": endpoint_params or []}],
    )
    response = MagicMock(status_code=200, text="{}", content=b"{}")
    response.json.return_value = {}
    response.headers = {"content-type": "application/json"}
    with patch("httpx.Client") as MockClient:
        inst = MockClient.return_value.__enter__.return_value
        inst.request.return_value = response
        assert client.call_tool("orders", arguments or {})["success"] is True
    return inst.request.call_args.kwargs["headers"]


def test_each_user_gets_their_own_identity_on_the_same_connection():
    first = _sent(CONFIG, _ctx())
    second = _sent(CONFIG, _ctx(email="omar@example.com", user_id="usr_2",
                                attributes={"department": "Ops"}))
    assert (first["X-User-Email"], first["X-Dept"], first["X-Actor"]) == (
        "dana@example.com", "Finance", "bow/usr_1")
    assert (second["X-User-Email"], second["X-Dept"], second["X-Actor"]) == (
        "omar@example.com", "Ops", "bow/usr_2")
    assert first["X-Tenant"] == second["X-Tenant"] == "acme"


def test_model_argument_cannot_impersonate_another_user():
    sent = _sent(
        CONFIG, _ctx(),
        arguments={"x-user-email": "ceo@example.com"},
        endpoint_params=[{"name": "x-user-email", "in": "header", "type": "string"}],
    )
    assert [v for k, v in sent.items() if k.lower() == "x-user-email"] == ["dana@example.com"]


# --------------------------------------------------------------------------- #
# save-time validation
# --------------------------------------------------------------------------- #

def test_valid_rules_pass_validation():
    validate_header_forwarding(CONFIG)
    validate_header_forwarding({"base_url": "https://api.example.com"})
    validate_header_forwarding({"header_injection": []})


@pytest.mark.parametrize(
    "rules",
    [
        [{"header": "X User", "source": "user.email"}],          # not a header name
        [{"header": "X-User\r\nX-Admin", "source": "user.email"}],
        [{"header": "X-User", "source": ""}],                    # nothing to send
        [{"header": "X-User", "source": "user.password"}],       # not whitelisted
        [{"header": "X-User", "source": "connection.credentials"}],
        [{"header": "X-User", "source": "membership.attr:"}],    # no attribute named
        {"X-User": "user.email"},                                 # not a list
    ],
)
def test_malformed_rules_are_rejected(rules):
    with pytest.raises(ValueError):
        validate_header_forwarding({"header_injection": rules})
