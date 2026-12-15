"""get_server_info picks the release notes of the running version, and only those."""

import pytest

import app.routes.changelog as changelog
from app.ai.tools.mcp.server_info import GetServerInfoMCPTool
from app.settings.config import settings

CHANGELOG = {
    "available": True,
    "versions": [
        {"version": "2.0.1", "date": "January 2, 2027", "entries": ["Newer fix"]},
        {"version": "2.0.0", "date": "January 1, 2027", "entries": ["**Feature** one", "Fix two"]},
        {"version": "1.9.9", "date": None, "entries": ["Older"]},
    ],
}


@pytest.fixture
def changelog_of(monkeypatch):
    def apply(data, version):
        monkeypatch.setattr(changelog, "_load_changelog", lambda: data)
        monkeypatch.setattr(settings, "PROJECT_VERSION", version)
    return apply


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["2.0.1", "2.0.0", "1.9.9"])
async def test_returns_the_entry_of_the_running_version(changelog_of, version):
    changelog_of(CHANGELOG, version)
    info = await GetServerInfoMCPTool().execute({}, None, None, None)
    entry = next(v for v in CHANGELOG["versions"] if v["version"] == version)
    assert info == {
        "name": "bagofwords",
        "version": version,
        "release_date": entry["date"],
        "release_notes": entry["entries"],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [
    CHANGELOG,                                   # version not listed yet
    {"available": False, "versions": []},        # CHANGELOG.md missing
])
async def test_unlisted_version_still_reports_the_version(changelog_of, data):
    changelog_of(data, "3.0.0")
    info = await GetServerInfoMCPTool().execute({}, None, None, None)
    assert info["version"] == "3.0.0"
    assert info["release_notes"] == []
    assert info["release_date"] is None
