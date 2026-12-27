"""Repro: the Shared tab's "Can edit" chip counts dashboards its list never
shows, when they carry a monitoring marker (bow_source_access) the reader
lacks the scope for.

A group is granted edit on three dashboards. Two come from a conversation
that was stamped as monitoring-sourced before c877dc16c (that fix stopped new
stamps from spreading but left existing ones in place), and are published
*after* it: publishing copies the conversation's stamp onto the release. The
group member gets "Can edit 3", one card, and 403 on the other two.

This test asserts today's behaviour, so it passes while the bug is there.
"""
import json

import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish
from tests.e2e.dashboards.test_collaboration import _rows

CLEAN = "conv_one_dash/dash"
STAMPED = ("conv_three_dash/dash_sales", "conv_three_dash/dash_stock")
OWNER = "bow_scoped"  # holds manage_settings: org-wide monitoring scope
READER = "group_share"  # a plain member of the "analysts" group, no monitoring scope


def _old_stamp(corpus):
    """A stamp as the lineage spread left it: org-wide (scope_ids None)."""
    return {"version": 1, "source_id": "builtin:bow", "organization_id": corpus.cast.org_id,
            "report_ids": [], "scope_ids": None}


@pytest.mark.e2e
def test_can_edit_chip_counts_stamped_dashboards_the_list_hides(corpus, corpus_rows, test_client):
    # The owner may read monitoring data (as whoever built these did).
    clean = own(corpus_rows, corpus, CLEAN, owner=OWNER)
    stamped = [own(corpus_rows, corpus, key, owner=OWNER) for key in STAMPED]

    # The conversation was stamped before the fix; nothing repaired it.
    corpus_rows.update("reports", corpus.reports["conv_three_dash"], bow_source_access=_old_stamp(corpus))
    # Published now: the release inherits the conversation's stamp.
    for aid in (clean, *stamped):
        publish(aid)
    for aid in stamped:
        (row,) = _rows(corpus_rows, "SELECT r.bow_source_access FROM artifact_releases r "
                                    "JOIN artifacts a ON a.published_release_id = r.id WHERE a.id = :a", a=aid)
        access = row["bow_source_access"]
        access = json.loads(access) if isinstance(access, str) else access
        assert access and access["scope_ids"] is None, access

    for aid in (clean, *stamped):
        resp = test_client.put(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, OWNER), json={
            "visibility": "none", "editor_group_ids": [corpus.cast.groups["analysts"]]})
        assert resp.status_code == 200, resp.text
    reader = as_(corpus, READER)

    facets = test_client.get("/api/artifacts/facets", params={"filter": "shared"}, headers=reader)
    assert facets.status_code == 200, facets.text
    counted = facets.json()["access"]["edit"]

    listed = test_client.get("/api/artifacts", params={"filter": "shared", "access": "edit", "limit": 100},
                             headers=reader)
    assert listed.status_code == 200, listed.text
    shown = {d["id"] for d in listed.json()["dashboards"]}
    mine = {clean, *stamped}

    print(f"\nCan edit chip: {counted}; cards shown of ours: {len(shown & mine)}; "
          f"meta.total: {listed.json()['meta'].get('total')}")
    assert counted >= 3                 # all three are counted ...
    assert shown & mine == {clean}      # ... only the clean one is listed

    # Opening a hidden one by its link: refused for monitoring access, not "not found".
    for aid in stamped:
        resp = test_client.get(f"/api/d/{aid}", headers=reader)
        print(f"/d/{aid[:8]}: {resp.status_code} {resp.text[:120]}")
        assert resp.status_code == 403, resp.text
    assert test_client.get(f"/api/d/{clean}", headers=reader).status_code == 200
