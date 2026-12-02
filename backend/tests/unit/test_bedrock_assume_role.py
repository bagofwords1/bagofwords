"""Bedrock under an assumed IAM role and with temporary STS keys.

Contract: whatever identity the admin configures is the identity Bedrock
requests are signed with. Checked by asking STS (moto) who the client's own
credentials belong to, so no Bedrock call is needed.
"""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.ai.llm.clients.bedrock_client import BedrockClient
from app.ai.llm.llm import LLM
from app.core import aws_session
from app.models.llm_provider import LLMProvider
from app.services.llm_service import LLMService
from app.settings.config import settings

_REGION = "eu-central-1"
_ROLE = "arn:aws:iam::123456789012:role/bedrock-role-dev"


@pytest.fixture
def aws():
    from moto import mock_aws

    aws_session._ROLE_CREDS_CACHE.clear()
    with mock_aws():
        yield
    aws_session._ROLE_CREDS_CACHE.clear()


def _signing_credentials(client: BedrockClient):
    return client.client._request_signer._credentials.get_frozen_credentials()


def _caller_arn(creds) -> str:
    import boto3

    sts = boto3.client(
        "sts", region_name=_REGION,
        aws_access_key_id=creds.access_key, aws_secret_access_key=creds.secret_key,
        aws_session_token=creds.token,
    )
    return sts.get_caller_identity()["Arn"]


@pytest.mark.parametrize("auth_mode,keys", [
    ("iam", {}),
    ("access_keys", {"aws_access_key_id": "AKIAUSERKEY", "aws_secret_access_key": "user-secret"}),
])
def test_requests_are_signed_as_the_assumed_role(aws, auth_mode, keys):
    client = BedrockClient(
        region=_REGION, auth_mode=auth_mode, role_arn=_ROLE, external_id="ext-123", **keys,
    )
    arn = _caller_arn(_signing_credentials(client))
    assert arn.endswith(":assumed-role/bedrock-role-dev/bow-llm")


def test_role_session_name_is_configurable(aws):
    client = BedrockClient(region=_REGION, auth_mode="iam", role_arn=_ROLE, role_session_name="acme-prod")
    assert _caller_arn(_signing_credentials(client)).endswith("/bedrock-role-dev/acme-prod")


def test_access_keys_carry_the_session_token():
    client = BedrockClient(
        region=_REGION, auth_mode="access_keys",
        aws_access_key_id="ASIATEMPKEY", aws_secret_access_key="temp-secret",
        aws_session_token="temp-token",
    )
    creds = _signing_credentials(client)
    assert (creds.access_key, creds.secret_key, creds.token) == ("ASIATEMPKEY", "temp-secret", "temp-token")


def test_without_a_role_access_keys_sign_as_the_user():
    client = BedrockClient(
        region=_REGION, auth_mode="access_keys",
        aws_access_key_id="AKIAUSERKEY", aws_secret_access_key="user-secret",
    )
    creds = _signing_credentials(client)
    assert creds.access_key == "AKIAUSERKEY" and creds.token is None


def test_role_credentials_refresh_before_they_expire(aws):
    client = BedrockClient(region=_REGION, auth_mode="iam", role_arn=_ROLE)
    live = client.client._request_signer._credentials
    first = live.get_frozen_credentials().access_key
    # Pretend the STS credentials are about to expire.
    live._expiry_time = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=30)
    second = live.get_frozen_credentials().access_key
    assert second != first
    assert _caller_arn(live.get_frozen_credentials()).endswith(":assumed-role/bedrock-role-dev/bow-llm")


def test_clients_with_the_same_settings_share_role_credentials(aws):
    a = BedrockClient(region=_REGION, auth_mode="iam", role_arn=_ROLE)
    b = BedrockClient(region=_REGION, auth_mode="iam", role_arn=_ROLE)
    c = BedrockClient(region=_REGION, auth_mode="iam", role_arn=_ROLE, external_id="other")
    assert _signing_credentials(a).access_key == _signing_credentials(b).access_key
    assert _signing_credentials(c).access_key != _signing_credentials(a).access_key


# ---------------------------------------------------------------------------
# Saved provider → LLM client
# ---------------------------------------------------------------------------

def _provider(additional_config: dict, credentials: dict) -> LLMProvider:
    provider = LLMProvider(name="bedrock", provider_type="bedrock", organization_id="org-1")
    provider.additional_config = None
    LLMService()._set_provider_credentials(provider, {"region": _REGION, **additional_config, **credentials})
    return provider


def _llm(provider: LLMProvider) -> LLM:
    return LLM(SimpleNamespace(
        model_id="eu.anthropic.claude-sonnet-4-6", provider=provider,
        organization_id="org-1", config=None, supports_vision=False,
    ))


def test_saved_provider_assumes_its_role_from_stored_keys(aws):
    provider = _provider(
        {"auth_mode": "access_keys", "role_arn": _ROLE, "external_id": "ext-123"},
        {"aws_access_key_id": "AKIAUSERKEY", "aws_secret_access_key": "user-secret"},
    )
    llm = _llm(provider)
    assert _caller_arn(_signing_credentials(llm.client)).endswith(":assumed-role/bedrock-role-dev/bow-llm")


def test_saved_provider_signs_with_its_stored_session_token():
    provider = _provider(
        {"auth_mode": "access_keys"},
        {"aws_access_key_id": "ASIATEMPKEY", "aws_secret_access_key": "temp-secret", "aws_session_token": "temp-token"},
    )
    assert _signing_credentials(_llm(provider).client).token == "temp-token"


def test_api_key_mode_ignores_a_leftover_role():
    provider = _provider({"auth_mode": "api_key", "role_arn": _ROLE}, {"api_key": "bedrock-key"})
    client = _llm(provider).client
    from botocore import UNSIGNED
    assert client.client.meta.config.signature_version is UNSIGNED


# ---------------------------------------------------------------------------
# Storing the settings
# ---------------------------------------------------------------------------

def _stored_token(provider: LLMProvider):
    return provider.decrypt_extra_secrets().get("aws_session_token")


def test_session_token_is_stored_encrypted():
    provider = _provider(
        {"auth_mode": "access_keys"},
        {"aws_access_key_id": "ASIATEMPKEY", "aws_secret_access_key": "s", "aws_session_token": "temp-token"},
    )
    assert "temp-token" not in (provider.extra_secrets or "")
    assert "temp-token" not in json.dumps(provider.additional_config)
    assert json.loads(Fernet(settings.bow_config.encryption_key).decrypt(provider.extra_secrets.encode())) == {
        "aws_session_token": "temp-token"
    }


def test_new_keys_without_a_token_drop_the_old_token():
    provider = _provider(
        {"auth_mode": "access_keys"},
        {"aws_access_key_id": "ASIAOLD", "aws_secret_access_key": "s", "aws_session_token": "old-token"},
    )
    LLMService()._set_provider_credentials(provider, {"aws_access_key_id": "AKIANEW", "aws_secret_access_key": "s2"})
    assert _stored_token(provider) is None
    assert provider.decrypt_credentials() == ("AKIANEW", "s2")


def test_saving_without_new_keys_keeps_the_token():
    provider = _provider(
        {"auth_mode": "access_keys"},
        {"aws_access_key_id": "ASIAOLD", "aws_secret_access_key": "s", "aws_session_token": "old-token"},
    )
    LLMService()._set_provider_credentials(provider, {"region": "us-east-1", "aws_session_token": ""})
    assert _stored_token(provider) == "old-token"


def test_role_settings_round_trip_and_clear():
    provider = _provider({"auth_mode": "iam", "role_arn": _ROLE, "external_id": "ext-123", "role_session_name": "acme"}, {})
    assert {k: provider.additional_config[k] for k in ("role_arn", "external_id", "role_session_name")} == {
        "role_arn": _ROLE, "external_id": "ext-123", "role_session_name": "acme",
    }
    LLMService()._set_provider_credentials(provider, {"role_arn": "", "external_id": None, "role_session_name": ""})
    assert not {"role_arn", "external_id", "role_session_name"} & set(provider.additional_config)


@pytest.mark.parametrize("field,value", [
    ("role_arn", "bedrock-role-dev"),
    ("role_arn", "arn:aws:iam::123:role/x"),
    ("role_arn", "arn:aws:iam::123456789012:user/alice"),
    ("role_session_name", "has spaces"),
    ("external_id", "x"),
])
def test_malformed_role_settings_are_rejected(field, value):
    with pytest.raises(HTTPException) as exc:
        _provider({"auth_mode": "iam", field: value}, {})
    assert exc.value.status_code == 400


@pytest.mark.parametrize("arn", [
    "arn:aws:iam::123456789012:role/bedrock-role-dev",
    "arn:aws:iam::123456789012:role/service-role/path/Name+=,.@-_",
    "arn:aws-us-gov:iam::123456789012:role/r",
    "arn:aws-cn:iam::123456789012:role/r",
])
def test_role_arns_in_every_partition_are_accepted(arn):
    assert _provider({"auth_mode": "iam", "role_arn": arn}, {}).additional_config["role_arn"] == arn


# ---------------------------------------------------------------------------
# Connection-test hint
# ---------------------------------------------------------------------------

_DENIED_AS_USER = (
    "An error occurred (AccessDeniedException) when calling the ConverseStream operation: "
    "User: arn:aws:iam::123456789012:user/alice is not authorized to perform: "
    "bedrock:InvokeModelWithResponseStream"
)


def test_access_denied_as_an_iam_user_suggests_a_role():
    llm = _llm(_provider({"auth_mode": "access_keys"}, {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"}))
    assert "Role ARN" in llm._bedrock_access_hint(RuntimeError(_DENIED_AS_USER))


def test_no_role_hint_once_a_role_is_set_or_for_other_errors():
    with_role = _llm(_provider(
        {"auth_mode": "access_keys", "role_arn": _ROLE},
        {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"},
    ))
    assert with_role._bedrock_access_hint(RuntimeError(_DENIED_AS_USER)) == ""
    no_role = _llm(_provider({"auth_mode": "access_keys"}, {"aws_access_key_id": "AKIA", "aws_secret_access_key": "s"}))
    assert no_role._bedrock_access_hint(RuntimeError("ThrottlingException: slow down")) == ""


def _token_provider():
    return _provider(
        {"auth_mode": "access_keys"},
        {"aws_access_key_id": "ASIAOLD", "aws_secret_access_key": "s", "aws_session_token": "old-token"},
    )


def test_a_new_secret_without_a_token_drops_the_old_token():
    provider = _token_provider()
    LLMService()._set_provider_credentials(provider, {"aws_secret_access_key": "s2"})
    assert _stored_token(provider) is None


@pytest.mark.parametrize("mode", ["iam", "api_key"])
def test_leaving_access_keys_auth_drops_the_token(mode):
    provider = _token_provider()
    LLMService()._set_provider_credentials(provider, {"auth_mode": mode, "api_key": "k"})
    assert _stored_token(provider) is None


def test_resubmitting_the_same_token_is_not_a_credential_change():
    provider = _token_provider()
    before = provider.extra_secrets
    LLMService()._set_provider_credentials(provider, {"aws_session_token": "old-token"})
    assert provider.extra_secrets == before


def test_role_details_go_with_the_role():
    provider = _provider({"auth_mode": "iam", "role_arn": _ROLE, "external_id": "ext-123", "role_session_name": "acme"}, {})
    LLMService()._set_provider_credentials(provider, {"role_arn": ""})
    assert not {"external_id", "role_session_name"} & set(provider.additional_config or {})


def test_api_key_auth_drops_the_role():
    provider = _provider({"auth_mode": "iam", "role_arn": _ROLE, "external_id": "ext-123"}, {})
    LLMService()._set_provider_credentials(provider, {"auth_mode": "api_key", "api_key": "k", "role_arn": _ROLE})
    assert not {"role_arn", "external_id", "role_session_name"} & set(provider.additional_config or {})
