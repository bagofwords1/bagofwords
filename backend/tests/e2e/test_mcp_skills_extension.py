"""BOW's own skills over the MCP Skills extension (SEP-2640).

Contract:
- Opt-in: only a client that declares ``io.modelcontextprotocol/skills`` in
  ``initialize`` capabilities is told the server speaks it. Every other client
  gets exactly the capabilities it got before; a 2024-11-05 client also gets no
  ``instructions`` (that field starts at 2025-03-26).
- Every client from 2025-03-26 on gets short ``instructions`` pointing at the
  skills it may use.
- ``skills/list`` / ``skills/get`` follow the extension's shapes: each skill's
  URI ends in its name, and each listed file's digest and size match the bytes
  ``resources/read`` returns.
- A skill is offered only to callers who can use its tools: a member sees no
  training skill, cannot get it and cannot read it. ``resources/list`` and
  ``tools/list`` are unchanged by skills.

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_mcp_skills_extension.py --db=sqlite
"""
import hashlib
import uuid

import pytest

from app.routes.mcp import MCP_CAPABILITIES

EXT = "io.modelcontextprotocol/skills"


@pytest.fixture
def callers(test_client, create_user, login_user, whoami, enable_mcp, create_api_key):
    """admin of a fresh org, and a plain member of the same org."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    enable_mcp(user_token=token, org_id=org_id)
    email = f"skills-member-{uuid.uuid4().hex[:8]}@example.com"
    r = test_client.post(f"/api/organizations/{org_id}/members",
                         json={"organization_id": org_id, "email": email, "role": "member"},
                         headers={"Authorization": f"Bearer {token}", "X-Organization-Id": org_id})
    assert r.status_code == 200, r.text
    member = create_user(email=email)
    member_token = login_user(member["email"], member["password"])

    def make(tok):
        key = create_api_key(user_token=tok, org_id=org_id)["key"]

        def rpc(method, params=None):
            r = test_client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                                 headers={"X-API-Key": key})
            assert r.status_code == 200, r.text
            return r.json()
        return rpc

    return {"admin": make(token), "member": make(member_token)}


def _init(rpc, version, extensions=None):
    caps = {"extensions": extensions} if extensions is not None else {}
    return rpc("initialize", {"protocolVersion": version, "capabilities": caps,
                              "clientInfo": {"name": "test", "version": "1"}})["result"]


@pytest.mark.parametrize("version", ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
def test_a_client_that_does_not_opt_in_sees_the_capabilities_it_always_did(callers, version):
    result = _init(callers["admin"], version)
    assert result["protocolVersion"] == version
    assert result["capabilities"] == MCP_CAPABILITIES
    assert "extensions" not in result["capabilities"]
    if version == "2024-11-05":
        assert "instructions" not in result
    else:
        assert "run_completion" in result["instructions"]


def test_a_client_that_opts_in_is_told_and_gets_the_skills(callers):
    rpc = callers["admin"]
    result = _init(rpc, "2025-11-25", extensions={EXT: {}})
    assert result["capabilities"]["extensions"] == {EXT: {}}
    assert result["capabilities"]["resources"] == {}  # the extension requires resources

    listed = rpc("skills/list")["result"]
    assert listed["resultType"] == "complete"
    assert listed["cacheScope"] == "private" and listed["ttlMs"] > 0
    skills = {s["frontmatter"]["name"]: s for s in listed["skills"]}
    assert set(skills) == {"bow", "bow-dashboards", "bow-train"}

    for name, skill in skills.items():
        assert skill["uri"] == f"skill://{name}/SKILL.md"
        assert skill["frontmatter"]["description"]
        for res in skill["resources"]:
            content = rpc("resources/read", {"uri": res["uri"]})["result"]["contents"][0]
            raw = content["text"].encode("utf-8")
            assert res["digest"] == "sha256:" + hashlib.sha256(raw).hexdigest()
            assert res["size"] == len(raw)
            assert content["mimeType"] == "text/markdown"
        got = rpc("skills/get", {"uri": skill["uri"]})["result"]
        assert got["skill"] == skill and got["resultType"] == "complete"

    assert "skill://bow-train/SKILL.md" in result["instructions"]


def test_unknown_skills_are_invalid_params(callers):
    rpc = callers["admin"]
    assert rpc("skills/get", {"uri": "skill://nope/SKILL.md"})["error"]["code"] == -32602
    assert rpc("skills/get", {})["error"]["code"] == -32602
    assert rpc("resources/read", {"uri": "skill://bow/missing.md"})["error"]["code"] == -32602


def test_a_member_is_not_offered_the_training_skill(callers):
    rpc = callers["member"]
    names = {s["frontmatter"]["name"] for s in rpc("skills/list")["result"]["skills"]}
    assert "bow-train" not in names
    assert "bow" in names
    assert rpc("skills/get", {"uri": "skill://bow-train/SKILL.md"})["error"]["code"] == -32602
    assert rpc("resources/read", {"uri": "skill://bow-train/SKILL.md"})["error"]["code"] == -32602
    instructions = _init(rpc, "2025-11-25")["instructions"]
    assert "bow-train" not in instructions and "training" not in instructions


def test_skills_leave_resources_and_tools_lists_alone(callers):
    rpc = callers["admin"]
    uris = [r["uri"] for r in rpc("resources/list")["result"]["resources"]]
    assert uris and all(u.startswith("ui://") for u in uris)
    tools = {t["name"] for t in rpc("tools/list")["result"]["tools"]}
    assert "skills/list" not in tools and "run_completion" in tools
