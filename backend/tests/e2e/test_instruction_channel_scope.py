"""Instructions scoped to delivery channels and to one connection of a channel.

The contract:

* every channel a conversation can come through is offered by the picker
  endpoint, with the org's connections of it (an org may connect several
  WhatsApp numbers), and names only;
* a channel value ("whatsapp") covers every connection of it; a connection
  value ("whatsapp:<id>") covers that one alone, and never a web turn in the
  same conversation;
* a connection of another organization is refused; one that was disconnected
  stays on the instructions already listing it, which must not widen to
  "every channel".

What MCP clients see is covered in test_mcp_instruction_catalog.py.
"""
import uuid
from types import SimpleNamespace

import pytest

from tests.e2e.test_instruction_application_scope import _admin, _auth, _instruction
from tests.e2e.test_oauth_app import _allow_multiple_orgs  # noqa: F401 (fixture)

pytestmark = pytest.mark.e2e

CHANNELS = {"app", "slack", "teams", "whatsapp", "google_chat", "email", "mcp", "excel"}


@pytest.fixture
def connect_number(test_client, monkeypatch):
    """Connect a WhatsApp number through the API; only Meta's reply is faked."""
    from app.services.external_platform_service import ExternalPlatformService

    async def meta(self, access_token, phone_number_id):
        return {"success": True, "info": {"display_phone_number": f"+1 555 {phone_number_id}", "verified_name": "Demo"}}

    monkeypatch.setattr(ExternalPlatformService, "_test_whatsapp_token", meta)

    def _connect(headers, name=None):
        r = test_client.post("/api/settings/integrations/whatsapp", headers=headers, json={
            "access_token": "secret-token", "phone_number_id": uuid.uuid4().hex[:8], "waba_id": "w",
            "app_secret": "secret-app", "verify_token": "secret-verify", "name": name})
        assert r.status_code == 200, r.text
        return r.json()

    return _connect


async def _loaded(org_id, *, channel=None, platform_id=None):
    """Instruction ids the agent's context loads for a turn (its own path,
    including the instructions cache shared across conversations)."""
    from app.ai.context.context_hub import ContextHub
    from app.dependencies import async_session_maker
    from app.models.organization import Organization

    report = SimpleNamespace(id=str(uuid.uuid4()), mode="chat", external_platform_id=platform_id)
    head = SimpleNamespace(id=str(uuid.uuid4()), prompt={"content": "hello"}, external_platform=channel,
                           external_user_id=None)
    async with async_session_maker() as db:
        hub = ContextHub(db=db, organization=await db.get(Organization, org_id), report=report,
                         data_sources=[], user=None, head_completion=head)
        await hub.prime_static(query="hello")
        return {it.id for it in hub.get_view().static.instructions.items}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", sorted(CHANNELS))
async def test_channel_scoped_instruction_loads_on_that_channel_only(
        channel, test_client, create_user, login_user, whoami):
    token, org_id = _admin(create_user, login_user, whoami)
    headers = _auth(token, org_id)
    everywhere = _instruction(test_client, headers, None)["id"]
    only = _instruction(test_client, headers, [channel])["id"]
    others = _instruction(test_client, headers, sorted(CHANNELS - {channel}))["id"]

    loaded = await _loaded(org_id, channel=None if channel == "app" else channel)
    assert {everywhere, only} <= loaded and others not in loaded


@pytest.mark.asyncio
async def test_connection_scoped_instruction_loads_only_for_that_connection(
        test_client, create_user, login_user, whoami, connect_number):
    token, org_id = _admin(create_user, login_user, whoami)
    headers = _auth(token, org_id)
    a, b = connect_number(headers, "Sales")["id"], connect_number(headers, "Finance")["id"]
    every_number = _instruction(test_client, headers, ["whatsapp"])["id"]
    only_a = _instruction(test_client, headers, [f"whatsapp:{a}"])["id"]
    b_or_web = _instruction(test_client, headers, ["app", f"whatsapp:{b}"])["id"]
    mine = {every_number, only_a, b_or_web}

    # Same prompt back to back: a cache entry shared across numbers would hand
    # one of them the other's rules.
    assert await _loaded(org_id, channel="whatsapp", platform_id=a) & mine == {every_number, only_a}
    assert await _loaded(org_id, channel="whatsapp", platform_id=b) & mine == {every_number, b_or_web}
    # The same conversation continued in the web app is a web turn.
    assert await _loaded(org_id, platform_id=a) & mine == {b_or_web}


def test_channel_targets_list_every_channel_and_connection_without_secrets(
        test_client, create_user, login_user, whoami, connect_number, create_organization, _allow_multiple_orgs):
    token, org_id = _admin(create_user, login_user, whoami)
    headers = _auth(token, org_id)
    a, b = connect_number(headers, "Sales"), connect_number(headers, "Finance")
    r = test_client.put(f"/api/settings/integrations/{b['id']}", headers=headers, json={"is_active": False})
    assert r.status_code == 200, r.text
    other = _auth(token, create_organization(name=f"Other {uuid.uuid4().hex[:6]}", user_token=token))
    connect_number(other, "Elsewhere")

    r = test_client.get("/api/instructions/channel-targets", headers=headers)
    assert r.status_code == 200, r.text
    assert "secret" not in r.text
    by_key = {c["key"]: c for c in r.json()}
    assert set(by_key) == CHANNELS
    numbers = {i["value"]: i for i in by_key["whatsapp"]["instances"]}
    assert set(numbers) == {f"whatsapp:{a['id']}", f"whatsapp:{b['id']}"}
    assert numbers[f"whatsapp:{a['id']}"]["name"] == "Sales" and "555" in numbers[f"whatsapp:{a['id']}"]["detail"]
    assert numbers[f"whatsapp:{a['id']}"]["enabled"] is True and numbers[f"whatsapp:{b['id']}"]["enabled"] is False
    assert not any(c["instances"] for k, c in by_key.items() if k != "whatsapp")


@pytest.mark.asyncio
async def test_disconnected_number_keeps_its_scope_and_foreign_ones_are_refused(
        test_client, create_user, login_user, whoami, connect_number, create_organization, _allow_multiple_orgs):
    token, org_id = _admin(create_user, login_user, whoami)
    headers = _auth(token, org_id)
    other = _auth(token, create_organization(name=f"Other {uuid.uuid4().hex[:6]}", user_token=token))
    foreign = f"whatsapp:{connect_number(other)['id']}"
    number = connect_number(headers)["id"]
    mine = f"whatsapp:{number}"
    inst = _instruction(test_client, headers, [mine])

    # Another org's, one that never existed, and ours under the wrong channel.
    for bad in (foreign, f"whatsapp:{uuid.uuid4()}", f"slack:{number}"):
        r = test_client.post("/api/instructions/global", headers=headers, json={
            "text": "x", "status": "published", "applicable_channels": [bad]})
        assert r.status_code == 400 and r.json()["error_code"] == "INSTRUCTION_CHANNELS_INVALID", r.text
        r = test_client.put(f"/api/instructions/{inst['id']}", headers=headers, json={"applicable_channels": [bad]})
        assert r.status_code == 400, r.text

    assert test_client.delete(f"/api/settings/integrations/{number}", headers=headers).status_code == 200
    # The editor sends the scope back unchanged with an unrelated edit.
    r = test_client.put(f"/api/instructions/{inst['id']}", headers=headers, json={
        "text": "edited", "applicable_channels": [mine]})
    assert r.status_code == 200, r.text
    assert r.json()["applicable_channels"] == [mine]
    for channel in (None, "whatsapp", "slack"):
        assert inst["id"] not in await _loaded(org_id, channel=channel)
