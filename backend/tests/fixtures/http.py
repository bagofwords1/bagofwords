"""Request headers shared by the API tests."""


def auth_headers(token, org_id):
    """Headers of an authenticated request made in one organization."""
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
