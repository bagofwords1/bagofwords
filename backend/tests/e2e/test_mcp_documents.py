"""Documents over MCP: create_artifact (mode doc), get_artifact, edit_artifact.

The caller writes the markdown. A document is an artifact like any other: one
stable id, a new version per edit, and a version guard that hands back the
current text. A broken embed or edit saves nothing.
"""
import uuid

import pytest

from tests.e2e.test_mcp_artifact_versions import _seed_two_versions, mcp_user  # noqa: F401 - pytest fixture
from tests.e2e.test_run_query_params import _seed_query
from tests.fixtures.aio import run as _run

pytestmark = pytest.mark.e2e


def _create(u, markdown, **args):
    return u["call"]("create_artifact", {"report_id": u["report_id"], "mode": "doc", "markdown": markdown, **args})


def _versions(u, artifact_id):
    return len(u["call"]("get_artifact", {"artifact_id": artifact_id})["versions"])


def test_a_document_is_written_read_and_edited_under_one_id(mcp_user):  # noqa: F811
    u = mcp_user()
    viz = _run(_seed_query(u["report_id"], []))["viz_id"]
    made = _create(u, f"# Q3 review\n\nRevenue rose.\n\n{{{{viz:{viz}}}}}\n")
    assert made["success"], made
    assert made["mode"] == "doc" and made["version"] == 1 and made["visualization_ids"] == [viz]
    aid = made["artifact_id"]
    read = u["call"]("get_artifact", {"artifact_id": aid})
    assert read["mode"] == "doc" and "Revenue rose." in read["markdown"] and read["title"] == "Q3 review"

    edited = u["call"]("edit_artifact", {"report_id": u["report_id"], "artifact_id": aid,
                                         "edits": [{"find": "Revenue rose.", "replace": "Revenue rose 4%."}]})
    assert edited["success"], edited
    assert edited["artifact_id"] == aid and edited["version"] == 2 and edited["based_on_version"] == 1
    rewritten = u["call"]("edit_artifact", {"report_id": u["report_id"], "artifact_id": aid,
                                            "markdown": "# Q3\n\nAll new.", "expected_latest_version": 2})
    assert rewritten["success"] and rewritten["version"] == 3, rewritten
    assert u["call"]("get_artifact", {"artifact_id": aid})["markdown"].strip() == "# Q3\n\nAll new."


def test_a_document_can_be_renamed_without_resending_it(mcp_user):  # noqa: F811
    u = mcp_user()
    aid = _create(u, "# A\n\none")["artifact_id"]
    out = u["call"]("edit_artifact", {"report_id": u["report_id"], "artifact_id": aid, "title": "Memo"})
    assert out["success"], out
    read = u["call"]("get_artifact", {"artifact_id": aid})
    assert read["title"] == "Memo" and read["markdown"].strip() == "# A\n\none"


def test_a_stale_document_edit_returns_the_current_text(mcp_user):  # noqa: F811
    u = mcp_user()
    aid = _create(u, "# A\n\none")["artifact_id"]
    edit = {"report_id": u["report_id"], "artifact_id": aid, "expected_latest_version": 1}
    assert u["call"]("edit_artifact", {**edit, "markdown": "# A\n\ntwo"})["success"]
    stale = u["call"]("edit_artifact", {**edit, "markdown": "# A\n\nthree"})
    assert stale["success"] is False and stale["conflict"] is True and stale["latest_version"] == 2
    assert "two" in stale["latest_markdown"]
    assert _versions(u, aid) == 2


@pytest.mark.parametrize("change", [
    {"edits": [{"find": "not in the text", "replace": "x"}]},
    {"edits": [{"find": "one"}]},
    {"edit_instruction": "make it shorter"},
    {"markdown": "x", "edits": [{"find": "one", "replace": "x"}]},
    {"markdown": "{{viz:" + str(uuid.uuid4()) + "}}"},
])
def test_a_document_edit_that_cannot_apply_saves_nothing(mcp_user, change):  # noqa: F811
    u = mcp_user()
    aid = _create(u, "# A\n\none")["artifact_id"]
    out = u["call"]("edit_artifact", {"report_id": u["report_id"], "artifact_id": aid, **change})
    assert out["success"] is False and out["error_message"], out
    assert _versions(u, aid) == 1


@pytest.mark.parametrize("args", [
    {"mode": "doc"},
    {"mode": "doc", "markdown": "  "},
    {"mode": "doc", "markdown": "# A", "code": "<div/>"},
    {"mode": "page", "prompt": "a dashboard", "markdown": "# A"},
    {"mode": "page"},
])
def test_mixed_up_kinds_are_refused_before_anything_is_made(mcp_user, args):  # noqa: F811
    u = mcp_user()
    out = u["call"]("create_artifact", {"report_id": u["report_id"], **args})
    assert out["success"] is False and out["error_message"], out
    assert u["call"]("list_artifacts", {"report_id": u["report_id"]})["total"] == 0


def test_a_colleague_can_neither_write_into_the_report_nor_edit_its_document(mcp_user):  # noqa: F811
    u, other = mcp_user(), mcp_user()
    aid = _create(u, "# A\n\none")["artifact_id"]
    assert _create({**other, "report_id": u["report_id"]}, "# B")["success"] is False
    for report_id in (u["report_id"], other["report_id"]):
        out = other["call"]("edit_artifact", {"report_id": report_id, "artifact_id": aid, "markdown": "# mine"})
        assert out["success"] is False
    assert _versions(u, aid) == 1


def test_markdown_does_not_replace_a_dashboards_code(mcp_user):  # noqa: F811
    u = mcp_user()
    aid = _seed_two_versions(u["report_id"], "one", "two")["artifact_id"]
    out = u["call"]("edit_artifact", {"report_id": u["report_id"], "artifact_id": aid, "markdown": "# A"})
    assert out["success"] is False
    assert _versions(u, aid) == 2
