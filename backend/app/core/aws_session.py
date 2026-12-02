"""boto3 sessions from static keys, temporary STS keys or an assumed IAM role.

Shared by everything that signs AWS requests with per-tenant settings
(object storage, the Bedrock LLM provider). Assume-role credentials are
``RefreshableCredentials``: botocore re-runs ``sts:AssumeRole`` shortly before
they expire, so a long-running server never holds expired keys.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from typing import Optional

# Same shapes IAM enforces; checked when an admin saves the setting so a typo
# fails there, not at the first chat turn.
ROLE_ARN_RE = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]{1,512}$")
ROLE_SESSION_NAME_RE = re.compile(r"^[\w+=,.@-]{2,64}$")
EXTERNAL_ID_RE = re.compile(r"^[\w+=,.@:/-]{2,1224}$")


def _base_session(region, access_key_id, secret_access_key, session_token):
    import boto3

    if access_key_id and secret_access_key:
        return boto3.Session(
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            aws_session_token=session_token or None,
            region_name=region,
        )
    # boto3's own chain: IRSA, Pod Identity, ECS/EC2 roles, env, profile.
    return boto3.Session(region_name=region)


def _assume_role_credentials(
    base,
    *,
    region: Optional[str],
    role_arn: str,
    external_id: Optional[str],
    session_name: str,
    eager: bool,
):
    from botocore.credentials import (
        DeferredRefreshableCredentials,
        RefreshableCredentials,
    )

    # Regional STS endpoint: works in opt-in regions and from VPCs that only
    # reach the region's own endpoints.
    sts = base.client("sts", region_name=region) if region else base.client("sts")

    def _refresh():
        kwargs = {"RoleArn": role_arn, "RoleSessionName": session_name}
        if external_id:
            kwargs["ExternalId"] = external_id
        c = sts.assume_role(**kwargs)["Credentials"]
        return {
            "access_key": c["AccessKeyId"],
            "secret_key": c["SecretAccessKey"],
            "token": c["SessionToken"],
            "expiry_time": c["Expiration"].isoformat(),
        }

    if eager:
        return RefreshableCredentials.create_from_metadata(
            metadata=_refresh(), refresh_using=_refresh, method="sts-assume-role"
        )
    # First AssumeRole runs on first use (a request), not on construction, so
    # building a client never blocks the event loop on an STS round trip.
    return DeferredRefreshableCredentials(refresh_using=_refresh, method="sts-assume-role")


def _session_with_credentials(creds, region: Optional[str]):
    import boto3
    from botocore.session import get_session

    botocore_session = get_session()
    botocore_session._credentials = creds  # documented pattern for refreshable creds
    if region:
        botocore_session.set_config_variable("region", region)
    return boto3.Session(botocore_session=botocore_session)


def build_aws_session(
    *,
    region: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
    session_token: Optional[str] = None,
    role_arn: Optional[str] = None,
    external_id: Optional[str] = None,
    role_session_name: str = "bow",
    eager: bool = False,
):
    """A boto3 Session for the given settings.

    Base credentials are the static keys when both are given (plus the
    session token for temporary ``ASIA…`` keys), otherwise boto3's default
    chain. With ``role_arn`` the session acts as that role, assumed from the
    base credentials. ``eager`` runs the first AssumeRole now, so a bad role
    fails here instead of on the first request.
    """
    region = region or None
    base = _base_session(region, access_key_id, secret_access_key, session_token)
    if not role_arn:
        return base
    creds = _assume_role_credentials(
        base,
        region=region,
        role_arn=role_arn,
        external_id=external_id or None,
        session_name=role_session_name or "bow",
        eager=eager,
    )
    return _session_with_credentials(creds, region)


# Role credentials outlive a single client: LLM clients are rebuilt per agent
# step, and an AssumeRole per step would add an STS round trip each time and
# hit STS rate limits. Keyed by a digest of every input (secrets included), so
# changed keys or role settings never reuse old credentials.
_ROLE_CREDS_CACHE: "OrderedDict[str, object]" = OrderedDict()
_ROLE_CREDS_CACHE_MAX = 128
_ROLE_CREDS_LOCK = threading.Lock()


def _cache_key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def cached_aws_session(
    *,
    region: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
    session_token: Optional[str] = None,
    role_arn: Optional[str] = None,
    external_id: Optional[str] = None,
    role_session_name: str = "bow",
):
    """Like ``build_aws_session`` (never eager), but an assumed role's
    refreshing credentials are shared process-wide between sessions built
    from the same settings. Each call still returns a new boto3 Session,
    since Sessions are not thread-safe; the credentials object is.
    """
    region = region or None
    if not role_arn:
        return _base_session(region, access_key_id, secret_access_key, session_token)
    key = _cache_key(region, access_key_id, secret_access_key, session_token,
                     role_arn, external_id or None, role_session_name or "bow")
    with _ROLE_CREDS_LOCK:
        creds = _ROLE_CREDS_CACHE.get(key)
        if creds is not None:
            _ROLE_CREDS_CACHE.move_to_end(key)
    if creds is None:
        base = _base_session(region, access_key_id, secret_access_key, session_token)
        creds = _assume_role_credentials(
            base,
            region=region,
            role_arn=role_arn,
            external_id=external_id or None,
            session_name=role_session_name or "bow",
            eager=False,
        )
        with _ROLE_CREDS_LOCK:
            creds = _ROLE_CREDS_CACHE.setdefault(key, creds)
            _ROLE_CREDS_CACHE.move_to_end(key)
            while len(_ROLE_CREDS_CACHE) > _ROLE_CREDS_CACHE_MAX:
                _ROLE_CREDS_CACHE.popitem(last=False)
    return _session_with_credentials(creds, region)
