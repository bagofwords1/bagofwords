"""Gateway headers: the stored form, the merge rules of a save, and the KMS
Lighthouse client sending them.

The boundary for the client tests is the KMS Lighthouse mock acting as a
gateway (``STATE["required_headers"]``): a request without the headers is
answered 403 there and never reaches KMS.
"""
import inspect

import pytest

from app.data_sources import gateway_headers as gh
from app.data_sources.clients import kms_lighthouse_client as kc
from app.schemas.data_source_registry import REGISTRY, resolve_client_class
from tests.unit.test_kms_lighthouse_client import client, kms, kms_server, token_client  # noqa: F401

SECRET = "k3y-7f1c value/+=="
OTHER = "second-9d2e"


def test_a_saved_value_is_unreadable_at_rest_and_opens_to_what_was_entered():
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET, "X-Route": OTHER})
    assert set(stored) == {"X-Api-Key", "X-Route"}
    for plain in (SECRET, OTHER):
        assert plain not in str(stored)
    assert gh.open_gateway_headers(stored) == {"X-Api-Key": SECRET, "X-Route": OTHER}
    # Two saves of one value do not store the same text (nothing to compare across connections).
    assert gh.seal_gateway_headers({"X-Api-Key": SECRET}) != {"X-Api-Key": stored["X-Api-Key"]}


def test_the_api_view_keeps_names_and_drops_every_value():
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET})
    assert gh.mask_gateway_headers(stored) == {"X-Api-Key": ""}
    assert gh.mask_config({"base_url": "https://kms.example.com", gh.FIELD: stored}) == {
        "base_url": "https://kms.example.com", gh.FIELD: {"X-Api-Key": ""},
    }
    assert gh.mask_config({"base_url": "https://kms.example.com"}) == {"base_url": "https://kms.example.com"}


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_a_blank_value_keeps_the_saved_one_whatever_the_case_of_the_name(blank):
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET, "X-Route": OTHER})
    saved = gh.seal_gateway_headers({"x-api-key": blank, "X-Route": "changed-1"}, stored)
    assert gh.open_gateway_headers(saved) == {"x-api-key": SECRET, "X-Route": "changed-1"}
    # The kept entry is the stored one, not a new encryption of it.
    assert saved["x-api-key"] == stored["X-Api-Key"]


def test_a_name_left_out_of_a_save_is_removed():
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET, "X-Route": OTHER})
    assert gh.open_gateway_headers(gh.seal_gateway_headers({"X-Route": ""}, stored)) == {"X-Route": OTHER}
    assert gh.seal_gateway_headers({}, stored) == {}


def test_a_test_of_unsaved_changes_merges_without_storing_anything():
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET})
    merged = gh.overlay_gateway_headers({"X-Api-Key": "", "X-New": "typed-5"}, stored)
    assert merged["X-New"] == "typed-5"
    assert gh.open_gateway_headers(merged) == {"X-Api-Key": SECRET, "X-New": "typed-5"}


@pytest.mark.parametrize("headers", [
    {"Authorization": "Bearer abc"},
    {"cookie": "a=b"},
    {"Host": "elsewhere.example.com"},
    {"Content-Length": "5"},
    {"bad name": "v"},
    {"x:y": "v"},
    {"": "v"},
    {"X-Api-Key": ""},
    {"X-Api-Key": "line\nbreak"},
    {"X-Api-Key": "caf\u00e9"},
    {"X-Api-Key": "v" * (gh.MAX_VALUE_LENGTH + 1)},
    {"X-Api-Key": "one", "x-api-key": "two"},
    {f"X-H{n}": "v" for n in range(gh.MAX_HEADERS + 1)},
    {"X-Api-Key": 5},
    ["X-Api-Key"],
])
def test_an_unusable_header_is_refused_on_save_and_on_send(headers):
    with pytest.raises(gh.GatewayHeaderError):
        gh.seal_gateway_headers(headers)
    with pytest.raises(gh.GatewayHeaderError):
        gh.open_gateway_headers(headers)


def test_a_refusal_never_repeats_the_value():
    for headers in ({"X-Api-Key": SECRET + "\n" + OTHER}, {"Authorization": SECRET}, {"X-Api-Key": SECRET, "x-api-key": OTHER}):
        with pytest.raises(gh.GatewayHeaderError) as refused:
            gh.seal_gateway_headers(headers)
        assert SECRET not in str(refused.value) and OTHER not in str(refused.value)


def test_an_encrypted_value_is_accepted_only_where_it_is_already_saved():
    """A stored value is useless outside its own connection and name: a request
    cannot plant one to have another connection's secret sent somewhere."""
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET})
    token = stored["X-Api-Key"]
    assert gh.seal_gateway_headers({"X-Api-Key": token}, stored) == stored
    for incoming, saved in (({"X-Api-Key": token}, None), ({"X-Other": token}, stored)):
        with pytest.raises(gh.GatewayHeaderError):
            gh.seal_gateway_headers(incoming, saved)
        with pytest.raises(gh.GatewayHeaderError):
            gh.overlay_gateway_headers(incoming, saved)


def test_a_value_that_cannot_be_decrypted_says_so_without_guessing():
    with pytest.raises(gh.GatewayHeaderError):
        gh.open_gateway_headers({"X-Api-Key": "enc:v1:not-a-token"})
    assert gh.gateway_header_secrets({gh.FIELD: {"X-Api-Key": "enc:v1:not-a-token"}}) == []


def test_saved_values_are_masked_out_of_error_messages():
    from app.errors.redact import connection_secrets, sanitize_user_message

    config = {"base_url": "https://kms.example.com", gh.FIELD: gh.seal_gateway_headers({"X-Route": SECRET})}
    secrets = connection_secrets(config, {})
    assert SECRET in secrets
    assert SECRET not in sanitize_user_message(f"upstream said: bad header value {SECRET}", secrets)


def test_only_connectors_that_declare_the_field_are_touched():
    assert gh.supports_gateway_headers("kms_lighthouse") is True
    assert gh.supports_gateway_headers("postgresql") is False
    assert gh.supports_gateway_headers("no-such-type") is False
    untouched = {"host": "db.example.com", gh.FIELD: {"X-Api-Key": SECRET}}
    assert gh.seal_config("postgresql", untouched) == untouched
    sealed = gh.seal_config("kms_lighthouse", {"base_url": "https://kms.example.com", gh.FIELD: {"X-Api-Key": SECRET}})
    assert SECRET not in str(sealed) and gh.open_gateway_headers(sealed[gh.FIELD]) == {"X-Api-Key": SECRET}
    # An emptied field is dropped from the stored config rather than kept as {}.
    assert gh.FIELD not in gh.seal_config("kms_lighthouse", {"base_url": "https://kms.example.com", gh.FIELD: {}})


def test_every_connector_that_offers_the_field_has_a_client_that_takes_it():
    """The form shows the field for any config schema that declares it; a client
    that ignored the argument would save headers that are never sent."""
    declaring = [key for key in REGISTRY if gh.supports_gateway_headers(key)]
    assert "kms_lighthouse" in declaring
    for key in declaring:
        parameters = inspect.signature(resolve_client_class(key).__init__).parameters
        assert gh.FIELD in parameters, f"{key}: client does not accept {gh.FIELD}"
        schema = REGISTRY[key].config_schema.model_json_schema()["properties"][gh.FIELD]
        assert schema["ui:type"] == "secret_keyvalue", key


# --------------------------------------------------------------- KMS Lighthouse client

def _gateway(kms, headers):
    kms["mock"].STATE["required_headers"] = dict(headers)


@pytest.mark.parametrize("build", [client, token_client], ids=["login", "token"])
def test_kms_requests_pass_a_gateway_only_with_its_headers(kms, build):
    mock = kms["mock"]
    _gateway(kms, {"X-Api-Key": SECRET, "X-Route": OTHER})

    refused = build(kms).test_connection()
    assert refused["success"] is False
    assert mock.REQUEST_LOG == [], "a request the gateway turned away never reaches KMS"
    assert mock.STATE["gateway_refused"] >= 1

    kc.clear_session_cache()
    passed = build(kms, gateway_headers={"X-Api-Key": SECRET, "X-Route": OTHER})
    assert passed.test_connection()["success"] is True
    # Every request of a real read carries them, the login included.
    before = mock.STATE["gateway_refused"]
    assert passed.list_files(), "the mock tree has files"
    assert mock.STATE["gateway_refused"] == before
    assert mock.REQUEST_LOG, mock.REQUEST_LOG


def test_kms_client_opens_stored_values(kms):
    _gateway(kms, {"X-Api-Key": SECRET})
    stored = gh.seal_gateway_headers({"X-Api-Key": SECRET})
    assert token_client(kms, gateway_headers=stored).test_connection()["success"] is True


def test_kms_sign_in_cannot_be_replaced_by_a_gateway_header(kms):
    for headers in ({"Authorization": "Bearer " + SECRET}, {"Cookie": "JSESSIONID=" + SECRET}):
        with pytest.raises(kc.KmsError) as refused:
            token_client(kms, gateway_headers=headers)
        assert SECRET not in str(refused.value)
        assert refused.value.__cause__ is None and refused.value.__context__ is None
    assert kms["mock"].REQUEST_LOG == []


def test_a_wrong_gateway_value_fails_without_showing_it(kms):
    _gateway(kms, {"X-Api-Key": SECRET})
    result = token_client(kms, gateway_headers={"X-Api-Key": OTHER}).test_connection()
    assert result["success"] is False
    assert OTHER not in str(result) and SECRET not in str(result)


def test_a_login_the_gateway_turned_away_is_not_held_once_the_header_is_corrected(kms):
    """A wrong gateway value looks like a rejected login (403), which pauses new
    logins of that account. The pause must not outlive the correction."""
    _gateway(kms, {"X-Api-Key": SECRET})
    assert client(kms, gateway_headers={"X-Api-Key": OTHER}).test_connection()["success"] is False
    assert kms["mock"].STATE["login_count"] == 0, "the gateway answered, not KMS"
    assert client(kms, gateway_headers={"X-Api-Key": SECRET}).test_connection()["success"] is True


@pytest.mark.parametrize("build", [client, token_client], ids=["login", "token"])
def test_a_refusal_points_at_the_gateway_headers_only_where_they_can_be_the_cause(kms, build):
    # No gateway: a wrong sign-in reads the same with or without the feature.
    plain = build(kms, **({"password": "wrong-pass-77"} if build is client else {"api_token": "wrong-token-77"}))
    plain_message = plain.test_connection()["message"]
    kc.clear_session_cache()

    _gateway(kms, {"X-Api-Key": SECRET})
    wrong_header = build(kms, gateway_headers={"X-Api-Key": OTHER}).test_connection()
    assert wrong_header["success"] is False
    assert "gateway" in wrong_header["message"].lower()
    assert "gateway" not in plain_message.lower()
