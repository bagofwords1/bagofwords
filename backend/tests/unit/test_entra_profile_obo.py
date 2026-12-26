"""
Unit tests for the Entra profile-sync OBO fallback.

Customer Entra configs request an api://<client-id>/access_as_user scope at
login (needed for data-source OBO), so the stored login token's audience is the
app's own API and Graph /me rejects it with 401. The profile service must fall
back to an On-Behalf-Of exchange for a Graph User.Read token, keep it request-local, and
retry. No database or network — collaborators are patched.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.ee.oidc import profile_service
from app.ee.oidc.profile_service import (
    fetch_profile_fields,
)


def _http_status_error(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "https://graph.microsoft.com/v1.0/me")
    return httpx.HTTPStatusError(f"HTTP {status}", request=req, response=httpx.Response(status, request=req))


def _fake_account(token: str = "login-token") -> MagicMock:
    acc = MagicMock()
    acc.oauth_name = "entra"
    acc.access_token = token
    acc.refresh_token = None
    acc.expires_at = None
    return acc


@pytest.mark.asyncio
async def test_fetch_profile_non_401_errors_propagate():
    """Only 401 triggers the OBO fallback — other Graph errors surface as-is."""
    obo = AsyncMock()
    with (
        patch.object(profile_service, "resolve_user_profile", AsyncMock(side_effect=_http_status_error(500))),
        patch.object(profile_service, "_entra_oauth_account", AsyncMock(return_value=_fake_account())),
        patch.object(profile_service, "_obo_exchange_for_graph", obo),
        pytest.raises(httpx.HTTPStatusError),
    ):
        await fetch_profile_fields(MagicMock(), MagicMock(id="u1"), ["jobTitle"], access_token="login-token")
    obo.assert_not_awaited()
