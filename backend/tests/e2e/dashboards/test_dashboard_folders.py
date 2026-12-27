"""Dashboard folders (dashfold01): a tree people put dashboards in and share.

The contract, through the API:

- a folder is its owner's until shared; to anyone without a role it does not
  exist (404), and neither does what is only reachable through it;
- a role on a folder -- view, edit, manage -- reaches every folder below it
  that inherits access, and the dashboards in them: view opens the published
  dashboard (whatever its own visibility), edit makes an editor;
- limited access stops the chain; owners and roles count only for live
  members; an app user never gets more than view;
- putting a dashboard in a folder never changes its owner; deleting a folder
  sends its dashboards back to their owners' root;
- the dashboards list browses folders (`folder=<id>` / `folder=root`) and
  says when a card reached the reader through one.
"""
import uuid

import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, reads_monitoring

DASH = "conv_three_dash/dash_sales"
SIBLING = "conv_three_dash/dash_stock"


# ── helpers ───────────────────────────────────────────────────────────────

def _name(prefix="Folder"):
    return f"{prefix} {uuid.uuid4().hex[:6]}"


def _create(client, corpus, *, by="owner", parent=None, name=None, expect=201):
    body = {"name": name or _name()}
    if parent:
        body["parent_id"] = parent
    r = client.post("/api/dashboard-folders", json=body, headers=as_(corpus, by))
    assert r.status_code == expect, r.text
    return r.json()


def _share(client, corpus, folder_id, *, by="owner", users=(), groups=(), expect=200):
    shares = [{"user_id": corpus.cast.id(u), "role": role} for u, role in users]
    shares += [{"group_id": corpus.cast.groups[g], "role": role} for g, role in groups]
    r = client.put(f"/api/dashboard-folders/{folder_id}/shares", json={"shares": shares}, headers=as_(corpus, by))
    assert r.status_code == expect, r.text
    return r.json()


def _move(client, corpus, aid, folder_id, *, by="owner", confirm=False):
    return client.put(f"/api/artifacts/{aid}/folder", json={"folder_id": folder_id, "confirm_audience": confirm},
                      headers=as_(corpus, by))


def _opens(client, corpus, aid, person) -> int:
    return client.get(f"/api/d/{aid}", headers=as_(corpus, person)).status_code


def _caps(client, corpus, aid, person) -> set:
    r = client.get(f"/api/d/{aid}", headers=as_(corpus, person))
    return set(r.json().get("capabilities", [])) if r.status_code == 200 else set()


def _listed(client, corpus, person, **params):
    r = client.get("/api/artifacts", params={"limit": 100, **params}, headers=as_(corpus, person))
    assert r.status_code == 200, r.text
    return {c["id"]: c for c in r.json()["dashboards"]}


def _published_in_folder(client, corpus, corpus_rows, key=DASH):
    """A published dashboard nobody else can open, in a new folder of its owner."""
    aid = own(corpus_rows, corpus, key)
    publish(aid)
    folder = _create(client, corpus)
    assert _move(client, corpus, aid, folder["id"]).status_code == 200
    return aid, folder


# ── who sees a folder ─────────────────────────────────────────────────────

@pytest.mark.e2e
def test_a_folder_is_its_owners_until_shared(corpus, test_client):
    folder = _create(test_client, corpus)
    assert folder["role"] == "manage" and folder["is_owner"] is True and folder["shared"] is False
    mine = test_client.get("/api/dashboard-folders", params={"scope": "my"}, headers=as_(corpus, "owner")).json()
    assert folder["id"] in [f["id"] for f in mine["folders"]]
    for person, codes in (("member", {404}), ("other_org", {403, 404}), ("anonymous", {401})):
        r = test_client.get(f"/api/dashboard-folders/{folder['id']}", headers=as_(corpus, person))
        assert r.status_code in codes, (person, r.text)
        listed = test_client.get("/api/dashboard-folders", params={"scope": "shared"}, headers=as_(corpus, person))
        if listed.status_code == 200:
            assert folder["id"] not in [f["id"] for f in listed.json()["folders"]], person


@pytest.mark.e2e
@pytest.mark.parametrize("role", ["view", "edit", "manage"])
def test_a_shared_folder_shows_at_the_top_of_shared_with_the_role(corpus, test_client, role):
    folder = _create(test_client, corpus)
    _share(test_client, corpus, folder["id"], users=[("member", role)])
    shared = test_client.get("/api/dashboard-folders", params={"scope": "shared"}, headers=as_(corpus, "member"))
    found = {f["id"]: f for f in shared.json()["folders"]}
    assert found[folder["id"]]["role"] == role
    caps = set(found[folder["id"]]["capabilities"])
    assert ("add" in caps) == (role in ("edit", "manage"))
    assert ("share" in caps) == (role == "manage")
    assert "transfer" not in caps  # the owner's (and the org admin's)
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}", headers=as_(corpus, "owner")).json()["shared"]


# ── what a role opens ─────────────────────────────────────────────────────

@pytest.mark.e2e
def test_view_on_a_folder_opens_its_published_dashboards_whatever_their_visibility(corpus, corpus_rows,
                                                                                     test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    assert _opens(test_client, corpus, aid, "member") == 404  # private, not shared
    _share(test_client, corpus, folder["id"], users=[("member", "view")])
    assert _opens(test_client, corpus, aid, "member") == 200
    caps = _caps(test_client, corpus, aid, "member")
    assert "view" in caps and not {"edit", "publish", "share", "delete"} & caps
    assert test_client.get(f"/api/d/{aid}/draft", headers=as_(corpus, "member")).status_code == 404
    # The owner is still the owner.
    assert {"delete", "transfer"} <= _caps(test_client, corpus, aid, "owner")
    # Nobody else got it.
    assert _opens(test_client, corpus, aid, "direct_share") == 404

    card = _listed(test_client, corpus, "member", filter="shared")[aid]
    assert card["role"] == "view"
    assert card["access"]["primary"] == "folder" and card["access"]["via_name"] == folder["name"]
    assert card["folder"] == {"id": folder["id"], "name": folder["name"]}


@pytest.mark.e2e
def test_an_unpublished_dashboard_in_a_folder_is_its_editors_only(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    folder = _create(test_client, corpus)
    assert _move(test_client, corpus, aid, folder["id"]).status_code == 200
    _share(test_client, corpus, folder["id"], users=[("member", "view"), ("direct_share", "edit")])
    assert aid not in _listed(test_client, corpus, "member", filter="shared")
    assert _opens(test_client, corpus, aid, "member") == 404
    draft = test_client.get(f"/api/d/{aid}/draft", headers=as_(corpus, "direct_share"))
    assert draft.status_code == 200, draft.text
    assert _listed(test_client, corpus, "direct_share", filter="shared")[aid]["role"] == "edit"


@pytest.mark.e2e
@pytest.mark.parametrize("role", ["edit", "manage"])
def test_edit_on_a_folder_makes_an_editor_of_its_dashboards_not_their_owner(corpus, corpus_rows, test_client,
                                                                            role):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    _share(test_client, corpus, folder["id"], users=[("member", role)])
    caps = _caps(test_client, corpus, aid, "member")
    assert {"view", "edit", "publish", "share", "settings"} <= caps
    assert not {"delete", "transfer", "make_public", "run_identity"} & caps
    assert _listed(test_client, corpus, "member", filter="shared")[aid]["role"] == "edit"


@pytest.mark.e2e
def test_a_group_role_reaches_its_members_only(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    _share(test_client, corpus, folder["id"], groups=[("analysts", "view")])
    assert _opens(test_client, corpus, aid, "group_share") == 200
    assert _opens(test_client, corpus, aid, "group_removed") == 404  # left the group
    assert _opens(test_client, corpus, aid, "member") == 404


@pytest.mark.e2e
def test_roles_flow_down_until_limited_access_stops_them(corpus, corpus_rows, test_client):
    top = _create(test_client, corpus)
    middle = _create(test_client, corpus, parent=top["id"])
    bottom = _create(test_client, corpus, parent=middle["id"])
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert _move(test_client, corpus, aid, bottom["id"]).status_code == 200
    _share(test_client, corpus, top["id"], users=[("member", "view")])
    assert _opens(test_client, corpus, aid, "member") == 200
    got = test_client.get(f"/api/dashboard-folders/{bottom['id']}", headers=as_(corpus, "member")).json()
    assert got["role"] == "view" and [c["id"] for c in got["breadcrumbs"]] == [top["id"], middle["id"]]

    # Limited access on the middle folder: the chain stops there, for both below.
    r = test_client.put(f"/api/dashboard-folders/{middle['id']}/inheritance", json={"limited_access": True},
                        headers=as_(corpus, "owner"))
    assert r.status_code == 200 and r.json()["limited_access"] is True
    assert _opens(test_client, corpus, aid, "member") == 404
    assert test_client.get(f"/api/dashboard-folders/{bottom['id']}", headers=as_(corpus, "member")).status_code == 404
    assert _opens(test_client, corpus, aid, "owner") == 200

    # A share on the limited folder itself still counts, and flows on down.
    _share(test_client, corpus, middle["id"], users=[("direct_share", "view")])
    assert _opens(test_client, corpus, aid, "direct_share") == 200
    # Inheriting again brings the top's people back.
    test_client.put(f"/api/dashboard-folders/{middle['id']}/inheritance", json={"limited_access": False},
                    headers=as_(corpus, "owner"))
    assert _opens(test_client, corpus, aid, "member") == 200


@pytest.mark.e2e
def test_the_highest_role_on_the_chain_wins(corpus, corpus_rows, test_client):
    top = _create(test_client, corpus)
    child = _create(test_client, corpus, parent=top["id"])
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert _move(test_client, corpus, aid, child["id"]).status_code == 200
    _share(test_client, corpus, top["id"], users=[("member", "edit")])
    _share(test_client, corpus, child["id"], users=[("member", "view")])
    assert "edit" in _caps(test_client, corpus, aid, "member")
    _share(test_client, corpus, top["id"], users=[])
    caps = _caps(test_client, corpus, aid, "member")
    assert "view" in caps and "edit" not in caps


@pytest.mark.e2e
def test_a_member_who_leaves_loses_every_folder_role(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    _share(test_client, corpus, folder["id"], users=[("proj_revoked", "edit")])
    assert _opens(test_client, corpus, aid, "proj_revoked") == 200
    person = corpus.cast.people["proj_revoked"]
    r = test_client.delete(f"/api/organizations/{corpus.cast.org_id}/members/{person.membership_id}",
                           headers=as_(corpus, "admin"))
    assert r.status_code in (200, 204), r.text
    assert _opens(test_client, corpus, aid, "proj_revoked") in (403, 404)
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}",
                           headers=as_(corpus, "proj_revoked")).status_code in (403, 404)


@pytest.mark.e2e
def test_a_folder_is_shared_with_people_and_groups_of_the_organization_only(corpus, test_client):
    folder = _create(test_client, corpus)
    bad = test_client.put(f"/api/dashboard-folders/{folder['id']}/shares",
                          json={"shares": [{"user_id": corpus.cast.id("other_org"), "role": "view"}]},
                          headers=as_(corpus, "owner"))
    assert bad.status_code == 400 and bad.json()["error_code"] == "dashboard_folder.share_invalid"
    bad = test_client.put(f"/api/dashboard-folders/{folder['id']}/shares",
                          json={"shares": [{"user_id": corpus.cast.id("member"), "role": "owner"}]},
                          headers=as_(corpus, "owner"))
    assert bad.status_code == 422
    # Only its managers change who has it.
    _share(test_client, corpus, folder["id"], users=[("member", "edit")])
    _share(test_client, corpus, folder["id"], by="member", users=[("direct_share", "view")], expect=403)
    _share(test_client, corpus, folder["id"], users=[("member", "manage")])
    body = _share(test_client, corpus, folder["id"], by="member",
                  users=[("member", "manage"), ("direct_share", "view")])
    assert {(s["id"], s["role"]) for s in body["shares"]} == {
        (corpus.cast.id("member"), "manage"), (corpus.cast.id("direct_share"), "view")}


# ── putting dashboards in folders ─────────────────────────────────────────

@pytest.mark.e2e
def test_putting_a_dashboard_in_a_folder_needs_edit_there_and_keeps_its_owner(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    theirs = _create(test_client, corpus, by="member")
    # View on someone else's folder is not enough to put things in it.
    _share(test_client, corpus, theirs["id"], by="member", users=[("owner", "view")])
    r = _move(test_client, corpus, aid, theirs["id"])
    assert r.status_code == 403 and r.json()["error_code"] == "dashboard_folder.forbidden"
    _share(test_client, corpus, theirs["id"], by="member", users=[("owner", "edit")])
    assert _move(test_client, corpus, aid, theirs["id"]).status_code == 200
    # Still the owner's: the folder's owner reads it, and edits it (owners manage their folders).
    assert {"delete", "transfer"} <= _caps(test_client, corpus, aid, "owner")
    member_caps = _caps(test_client, corpus, aid, "member")
    assert "edit" in member_caps and not {"delete", "transfer"} & member_caps
    # Someone who cannot open it at all is told it does not exist.
    assert _move(test_client, corpus, aid, None, by="direct_share").status_code == 404
    # A view-only reader of it, with edit on a folder of their own, may not
    # put it there: that would share it.
    r = test_client.put(f"/api/artifacts/{aid}/sharing", json={"visibility": "shared",
                        "user_ids": [corpus.cast.id("direct_share")]}, headers=as_(corpus, "owner"))
    assert r.status_code == 200, r.text
    own_folder = _create(test_client, corpus, by="direct_share")
    # From a folder they cannot edit in, they may not take it out at all.
    r = _move(test_client, corpus, aid, own_folder["id"], by="direct_share")
    assert r.status_code == 403 and r.json()["params"]["need"] == "edit"
    # At its owner's root, what stops them is that putting it in shares it.
    assert _move(test_client, corpus, aid, None).status_code == 200
    r = _move(test_client, corpus, aid, own_folder["id"], by="direct_share")
    assert r.status_code == 403 and r.json()["params"]["need"] == "share"


@pytest.mark.e2e
def test_the_owner_or_the_folders_editors_take_a_dashboard_out(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    _share(test_client, corpus, folder["id"], users=[("member", "view"), ("direct_share", "edit")])
    assert _move(test_client, corpus, aid, None, by="member").status_code in (403, 404)
    assert _move(test_client, corpus, aid, None, by="direct_share").status_code == 200
    assert _opens(test_client, corpus, aid, "member") == 404
    assert aid in _listed(test_client, corpus, "owner", filter="my", folder="root")


@pytest.mark.e2e
def test_a_creator_run_dashboard_asks_before_more_people_see_its_creators_data(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    corpus_rows.update("artifacts", aid, shared_run_identity="creator")
    folder = _create(test_client, corpus)
    # The owner's own unshared folder reaches nobody new: no question.
    assert _move(test_client, corpus, aid, folder["id"]).status_code == 200
    shared = _create(test_client, corpus)
    _share(test_client, corpus, shared["id"], users=[("member", "view")], groups=[("analysts", "view")])
    audience = test_client.get(f"/api/dashboard-folders/{shared['id']}/audience", params={"artifact_id": aid},
                               headers=as_(corpus, "owner")).json()
    assert audience["creator_data"] is True and audience["new_people_count"] >= 2
    r = _move(test_client, corpus, aid, shared["id"])
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.audience_confirm"
    assert r.json()["params"]["count"] == audience["new_people_count"]
    assert _opens(test_client, corpus, aid, "member") == 404  # nothing moved
    assert _move(test_client, corpus, aid, shared["id"], confirm=True).status_code == 200
    assert _opens(test_client, corpus, aid, "member") == 200


# ── the tree itself ───────────────────────────────────────────────────────

@pytest.mark.e2e
def test_names_are_unique_per_place_ignoring_case(corpus, test_client):
    name = _name("Finance")
    top = _create(test_client, corpus, name=name)
    r = test_client.post("/api/dashboard-folders", json={"name": name.upper()}, headers=as_(corpus, "owner"))
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.name_taken"
    # Another person's root, or inside a folder, is another place.
    _create(test_client, corpus, by="member", name=name)
    child = _create(test_client, corpus, parent=top["id"], name=name)
    sibling = _create(test_client, corpus, parent=top["id"])
    r = test_client.patch(f"/api/dashboard-folders/{sibling['id']}", json={"name": child["name"]},
                          headers=as_(corpus, "owner"))
    assert r.status_code == 409


@pytest.mark.e2e
def test_a_folder_never_moves_inside_itself_nor_past_the_depth_limit(corpus, test_client):
    from app.services.dashboard_folders import MAX_DEPTH

    chain = [_create(test_client, corpus)]
    for _ in range(MAX_DEPTH - 1):
        chain.append(_create(test_client, corpus, parent=chain[-1]["id"]))
    r = test_client.post("/api/dashboard-folders", json={"name": _name(), "parent_id": chain[-1]["id"]},
                         headers=as_(corpus, "owner"))
    assert r.status_code == 400 and r.json()["error_code"] == "dashboard_folder.too_deep"
    r = test_client.put(f"/api/dashboard-folders/{chain[0]['id']}/parent", json={"parent_id": chain[3]["id"]},
                        headers=as_(corpus, "owner"))
    assert r.status_code == 400 and r.json()["error_code"] == "dashboard_folder.cycle"
    other = _create(test_client, corpus)
    # The whole chain under another root: one level too many.
    r = test_client.put(f"/api/dashboard-folders/{chain[0]['id']}/parent", json={"parent_id": other["id"]},
                        headers=as_(corpus, "owner"))
    assert r.status_code == 400 and r.json()["error_code"] == "dashboard_folder.too_deep"
    # All but its top: exactly the limit.
    r = test_client.put(f"/api/dashboard-folders/{chain[1]['id']}/parent", json={"parent_id": other["id"]},
                        headers=as_(corpus, "owner"))
    assert r.status_code == 200, r.text


@pytest.mark.e2e
def test_deleting_a_folder_sends_its_dashboards_back_to_their_owners(corpus, corpus_rows, test_client):
    top = _create(test_client, corpus)
    inner = _create(test_client, corpus, parent=top["id"])
    mine = own(corpus_rows, corpus, DASH)
    theirs = own(corpus_rows, corpus, SIBLING, owner="member")
    publish(mine)
    publish(theirs)
    _share(test_client, corpus, top["id"], users=[("member", "edit")])
    assert _move(test_client, corpus, mine, inner["id"]).status_code == 200
    assert _move(test_client, corpus, theirs, top["id"], by="member").status_code == 200
    # An editor may not delete it; a manager may.
    assert test_client.delete(f"/api/dashboard-folders/{top['id']}", headers=as_(corpus, "member")).status_code == 403
    r = test_client.delete(f"/api/dashboard-folders/{top['id']}", headers=as_(corpus, "owner"))
    assert r.status_code == 200 and r.json() == {"deleted_folders": 2, "returned_dashboards": 2}
    for fid in (top["id"], inner["id"]):
        assert test_client.get(f"/api/dashboard-folders/{fid}", headers=as_(corpus, "owner")).status_code == 404
    assert mine in _listed(test_client, corpus, "owner", filter="my", folder="root")
    assert theirs in _listed(test_client, corpus, "member", filter="my", folder="root")
    # Back to their own sharing: the folder's people no longer have them.
    assert _opens(test_client, corpus, mine, "member") == 404


@pytest.mark.e2e
def test_ownership_of_a_folder_is_handed_on_by_its_owner_or_the_admin(corpus, test_client):
    folder = _create(test_client, corpus)
    _share(test_client, corpus, folder["id"], users=[("member", "manage")])
    r = test_client.put(f"/api/dashboard-folders/{folder['id']}/owner", json={"user_id": corpus.cast.id("member")},
                        headers=as_(corpus, "member"))
    assert r.status_code == 403  # a manager is not the owner
    r = test_client.put(f"/api/dashboard-folders/{folder['id']}/owner",
                        json={"user_id": corpus.cast.id("other_org")}, headers=as_(corpus, "owner"))
    assert r.status_code == 400 and r.json()["error_code"] == "dashboard_folder.owner_invalid"
    r = test_client.put(f"/api/dashboard-folders/{folder['id']}/owner", json={"user_id": corpus.cast.id("member")},
                        headers=as_(corpus, "owner"))
    assert r.status_code == 200, r.text
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}", headers=as_(corpus, "member")).json()["is_owner"]
    # The previous owner keeps managing it.
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}",
                           headers=as_(corpus, "owner")).json()["role"] == "manage"
    # The organization's admin hands it on without holding a role on it.
    r = test_client.put(f"/api/dashboard-folders/{folder['id']}/owner",
                        json={"user_id": corpus.cast.id("direct_share")}, headers=as_(corpus, "admin"))
    assert r.status_code == 200, r.text


# ── the dashboards list ───────────────────────────────────────────────────

@pytest.mark.e2e
def test_the_list_browses_folders_and_searching_looks_everywhere(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    loose = own(corpus_rows, corpus, SIBLING)
    root = _listed(test_client, corpus, "owner", filter="my", folder="root")
    assert loose in root and aid not in root
    inside = _listed(test_client, corpus, "owner", filter="my", folder=folder["id"])
    assert set(inside) == {aid} and inside[aid]["folder"]["id"] == folder["id"]
    flat = _listed(test_client, corpus, "owner", filter="my")
    assert {aid, loose} <= set(flat)

    _share(test_client, corpus, folder["id"], users=[("member", "view")])
    shared_root = _listed(test_client, corpus, "member", filter="shared", folder="root")
    assert aid not in shared_root  # it shows in its folder
    assert aid in _listed(test_client, corpus, "member", filter="shared", folder=folder["id"])
    assert aid in _listed(test_client, corpus, "member", filter="shared", access="folder")

    r = test_client.get("/api/artifacts", params={"folder": folder["id"]}, headers=as_(corpus, "direct_share"))
    assert r.status_code == 404 and r.json()["error_code"] == "dashboard_folder.not_found"
    assert test_client.get("/api/artifacts", params={"folder": "nope"},
                           headers=as_(corpus, "owner")).status_code == 422
    facets = test_client.get("/api/artifacts/facets", params={"filter": "shared"},
                             headers=as_(corpus, "member")).json()
    assert facets["access"]["folder"] >= 1


@pytest.mark.e2e
def test_the_folder_page_lists_published_dashboards_and_subfolders(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    draft = own(corpus_rows, corpus, SIBLING)
    assert _move(test_client, corpus, draft, folder["id"]).status_code == 200
    sub = _create(test_client, corpus, parent=folder["id"])
    _share(test_client, corpus, folder["id"], users=[("member", "view")])
    page = test_client.get(f"/api/dashboard-folders/{folder['id']}/items", headers=as_(corpus, "member"))
    assert page.status_code == 200, page.text
    body = page.json()
    assert [d["id"] for d in body["dashboards"]] == [aid]
    assert [f["id"] for f in body["folders"]] == [sub["id"]]
    assert body["folder"]["id"] == folder["id"]


# ── app users ─────────────────────────────────────────────────────────────

@pytest.fixture
def app_member(test_client, corpus):
    org = corpus.cast.org_id
    members = test_client.get(f"/api/organizations/{org}/members", headers=as_(corpus, "admin")).json()
    membership = next(m for m in members if m.get("user_id") == corpus.cast.id("member"))
    r = test_client.put(f"/api/organizations/{org}/members/{membership['id']}", json={"role": "app_user"},
                        headers=as_(corpus, "admin"))
    assert r.status_code == 200, r.text
    return "member"


@pytest.mark.e2e
def test_an_app_user_reads_shared_folders_and_never_edits(corpus, corpus_rows, test_client, app_member):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    _share(test_client, corpus, folder["id"], users=[(app_member, "manage")])
    listed = test_client.get("/api/dashboard-folders", params={"scope": "shared"}, headers=as_(corpus, app_member))
    assert listed.status_code == 200, listed.text
    found = {f["id"]: f for f in listed.json()["folders"]}
    assert found[folder["id"]]["role"] == "view"  # capped: editing is the workspace
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}/items",
                           headers=as_(corpus, app_member)).status_code == 200
    assert _opens(test_client, corpus, aid, app_member) == 200
    assert "edit" not in _caps(test_client, corpus, aid, app_member)
    r = test_client.post("/api/dashboard-folders", json={"name": _name()}, headers=as_(corpus, app_member))
    assert r.status_code == 403
    r = test_client.put(f"/api/dashboard-folders/{folder['id']}/shares", json={"shares": []},
                        headers=as_(corpus, app_member))
    assert r.status_code == 403


# ── asking for access ─────────────────────────────────────────────────────

@pytest.mark.e2e
def test_asking_for_a_folder_notifies_its_managers_once_a_week(corpus, test_client):
    folder = _create(test_client, corpus)
    _share(test_client, corpus, folder["id"], users=[("direct_share", "manage"), ("group_share", "view")])
    url = f"/api/dashboard-folders/{folder['id']}/access-requests"
    r = test_client.post(url, json={"note": "for the board deck"}, headers=as_(corpus, "member"))
    assert r.status_code == 200, r.text
    again = test_client.post(url, json={}, headers=as_(corpus, "member"))
    assert again.status_code == 409 and again.json()["error_code"] == "dashboard_folder.access_request_pending"
    has = test_client.post(url, json={}, headers=as_(corpus, "group_share"))
    assert has.status_code == 400

    def inbox(person):
        r = test_client.get("/api/notifications", headers=as_(corpus, person))
        assert r.status_code == 200, r.text
        body = r.json()
        rows = body.get("items", body) if isinstance(body, dict) else body
        return [n for n in rows if n.get("type") == "folder_access_request"]

    for manager in ("owner", "direct_share"):
        notes = inbox(manager)
        assert notes and notes[0]["subject"]["folder_id"] == folder["id"], manager
    assert not inbox("group_share")


@pytest.mark.e2e
def test_people_can_be_removed_and_shared_with_again(corpus, test_client):
    folder = _create(test_client, corpus)
    for role in ("view", "edit"):
        _share(test_client, corpus, folder["id"], users=[("member", role)])
        _share(test_client, corpus, folder["id"], users=[])
    # Handing it on and back, then sharing with the first owner again.
    for to, by in (("member", "owner"), ("owner", "member")):
        r = test_client.put(f"/api/dashboard-folders/{folder['id']}/owner", json={"user_id": corpus.cast.id(to)},
                            headers=as_(corpus, by))
        assert r.status_code == 200, r.text
    body = _share(test_client, corpus, folder["id"], users=[("member", "view")])
    assert [(s["id"], s["role"]) for s in body["shares"]] == [(corpus.cast.id("member"), "view")]


@pytest.mark.e2e
def test_the_admin_sees_a_folder_to_hand_it_on_but_not_its_dashboards(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    page = test_client.get(f"/api/dashboard-folders/{folder['id']}/items", headers=as_(corpus, "admin"))
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["folder"]["role"] is None and "transfer" in body["folder"]["capabilities"]
    assert body["dashboards"] == []
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}/items",
                           headers=as_(corpus, "member")).status_code == 404


@pytest.mark.e2e
def test_the_dashboards_sharing_names_its_folder_to_the_folders_people_only(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    _share(test_client, corpus, folder["id"], users=[("member", "view"), ("group_share", "view")])
    body = test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()
    assert body["folder"]["id"] == folder["id"] and body["folder"]["people_count"] == 3
    # An editor by a grant of the dashboard, with no role on the folder.
    r = test_client.put(f"/api/artifacts/{aid}/sharing", json={"visibility": "none",
                        "editor_user_ids": [corpus.cast.id("direct_share")]}, headers=as_(corpus, "owner"))
    assert r.status_code == 200, r.text
    body = test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "direct_share")).json()
    assert body.get("folder") is None


@pytest.mark.e2e
def test_who_has_a_folder_is_for_its_editors_and_managers_not_its_viewers(corpus, test_client):
    folder = _create(test_client, corpus)
    _share(test_client, corpus, folder["id"], users=[("member", "view"), ("direct_share", "edit")])
    url = f"/api/dashboard-folders/{folder['id']}/shares"
    viewer = test_client.get(url, headers=as_(corpus, "member"))
    assert viewer.status_code == 403 and viewer.json()["error_code"] == "dashboard_folder.forbidden"
    # A viewer still learns that it is shared, not with whom.
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}", headers=as_(corpus, "member")).json()["shared"]
    editor = test_client.get(url, headers=as_(corpus, "direct_share"))
    assert editor.status_code == 200 and editor.json()["can_manage"] is False
    assert {s["id"] for s in editor.json()["shares"]} == {corpus.cast.id("member"), corpus.cast.id("direct_share")}
    _share(test_client, corpus, folder["id"], by="direct_share", users=[], expect=403)
    assert test_client.get(url, headers=as_(corpus, "owner")).json()["can_manage"] is True


@pytest.mark.e2e
def test_a_dashboard_shared_directly_and_through_its_folder_shows_once(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    r = test_client.put(f"/api/artifacts/{aid}/sharing", json={"visibility": "shared",
                        "user_ids": [corpus.cast.id("member")]}, headers=as_(corpus, "owner"))
    assert r.status_code == 200, r.text
    # Shared directly only: a card of its own at the top of Shared.
    assert aid in _listed(test_client, corpus, "member", filter="shared", folder="root")
    _share(test_client, corpus, folder["id"], users=[("member", "view")])
    # And through its folder: in the folder only, once.
    assert aid not in _listed(test_client, corpus, "member", filter="shared", folder="root")
    assert list(_listed(test_client, corpus, "member", filter="shared", folder=folder["id"])) == [aid]
    flat = test_client.get("/api/artifacts", params={"filter": "shared", "limit": 100},
                           headers=as_(corpus, "member")).json()["dashboards"]
    cards = [c for c in flat if c["id"] == aid]
    assert len(cards) == 1
    assert cards[0]["access"]["reasons"][:2] == ["direct", "folder"] and cards[0]["access"]["primary"] == "direct"
    # Out of the folder's people again: back to its own card, the direct share stands.
    _share(test_client, corpus, folder["id"], users=[])
    assert aid in _listed(test_client, corpus, "member", filter="shared", folder="root")



# ── review round: what the first version let through ──────────────────────

@pytest.mark.e2e
def test_deleting_a_folder_keeps_someone_elses_folder_inside_that_the_deleter_cannot_see(corpus, corpus_rows,
                                                                                          test_client):
    top = _create(test_client, corpus)
    _share(test_client, corpus, top["id"], users=[("member", "edit")])
    theirs = _create(test_client, corpus, by="member", parent=top["id"])
    inner = _create(test_client, corpus, by="member", parent=theirs["id"])
    r = test_client.put(f"/api/dashboard-folders/{theirs['id']}/inheritance", json={"limited_access": True},
                        headers=as_(corpus, "member"))
    assert r.status_code == 200, r.text
    aid = own(corpus_rows, corpus, SIBLING, owner="member")
    publish(aid)
    assert _move(test_client, corpus, aid, inner["id"], by="member").status_code == 200
    assert test_client.get(f"/api/dashboard-folders/{theirs['id']}", headers=as_(corpus, "owner")).status_code == 404

    r = test_client.delete(f"/api/dashboard-folders/{top['id']}", headers=as_(corpus, "owner"))
    assert r.status_code == 200 and r.json() == {"deleted_folders": 1, "returned_dashboards": 0}
    # Theirs survives, with what is in it, at the top of their own tree.
    mine = test_client.get("/api/dashboard-folders", params={"scope": "my"}, headers=as_(corpus, "member")).json()
    assert theirs["id"] in [f["id"] for f in mine["folders"]]
    assert aid in _listed(test_client, corpus, "member", filter="my", folder=inner["id"])


def _creator_run_in(test_client, corpus, corpus_rows, folder_id):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    corpus_rows.update("artifacts", aid, shared_run_identity="creator")
    assert _move(test_client, corpus, aid, folder_id).status_code == 200
    return aid


@pytest.mark.e2e
def test_sharing_a_folder_asks_before_new_people_see_a_creators_data(corpus, corpus_rows, test_client):
    folder = _create(test_client, corpus)
    aid = _creator_run_in(test_client, corpus, corpus_rows, folder["id"])
    url = f"/api/dashboard-folders/{folder['id']}/shares"
    body = {"shares": [{"user_id": corpus.cast.id("member"), "role": "view"}]}
    r = test_client.put(url, json=body, headers=as_(corpus, "owner"))
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.audience_confirm"
    assert r.json()["params"]["count"] == 1
    assert _opens(test_client, corpus, aid, "member") == 404  # nothing was kept
    assert test_client.put(url, json={**body, "confirm_audience": True}, headers=as_(corpus, "owner")).status_code == 200
    assert _opens(test_client, corpus, aid, "member") == 200
    # Taking people away needs no question.
    assert test_client.put(url, json={"shares": []}, headers=as_(corpus, "owner")).status_code == 200


@pytest.mark.e2e
def test_moving_a_folder_or_inheriting_again_asks_before_new_people_see_a_creators_data(corpus, corpus_rows,
                                                                                       test_client):
    shared = _create(test_client, corpus)
    _share(test_client, corpus, shared["id"], users=[("member", "view")])
    folder = _create(test_client, corpus)
    aid = _creator_run_in(test_client, corpus, corpus_rows, folder["id"])
    move = f"/api/dashboard-folders/{folder['id']}/parent"
    r = test_client.put(move, json={"parent_id": shared["id"]}, headers=as_(corpus, "owner"))
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.audience_confirm"
    assert test_client.get(f"/api/dashboard-folders/{folder['id']}", headers=as_(corpus, "owner")).json()[
        "breadcrumbs"] == []  # still at the top
    # Limited first, then the move reaches nobody new; inheriting again asks.
    lim = f"/api/dashboard-folders/{folder['id']}/inheritance"
    assert test_client.put(lim, json={"limited_access": True}, headers=as_(corpus, "owner")).status_code == 200
    assert test_client.put(move, json={"parent_id": shared["id"]}, headers=as_(corpus, "owner")).status_code == 200
    r = test_client.put(lim, json={"limited_access": False}, headers=as_(corpus, "owner"))
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.audience_confirm"
    assert _opens(test_client, corpus, aid, "member") == 404
    r = test_client.put(lim, json={"limited_access": False, "confirm_audience": True}, headers=as_(corpus, "owner"))
    assert r.status_code == 200
    assert _opens(test_client, corpus, aid, "member") == 200


@pytest.mark.e2e
def test_the_audience_check_says_nothing_about_a_dashboard_the_caller_cannot_share(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    corpus_rows.update("artifacts", aid, shared_run_identity="creator")
    theirs = _create(test_client, corpus, by="member")
    _share(test_client, corpus, theirs["id"], by="member", users=[("group_share", "view")])
    url = f"/api/dashboard-folders/{theirs['id']}/audience"
    asked = test_client.get(url, params={"artifact_id": aid}, headers=as_(corpus, "member")).json()
    plain = test_client.get(url, headers=as_(corpus, "member")).json()
    assert asked == plain and asked["creator_data"] is False


@pytest.mark.e2e
def test_the_folder_page_pages_its_published_dashboards_only(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    draft = own(corpus_rows, corpus, SIBLING)
    assert _move(test_client, corpus, draft, folder["id"]).status_code == 200
    body = test_client.get(f"/api/dashboard-folders/{folder['id']}/items", params={"limit": 1},
                           headers=as_(corpus, "owner")).json()
    assert [d["id"] for d in body["dashboards"]] == [aid]
    assert body["meta"]["total"] == 1 and body["meta"]["has_next"] is False


@pytest.mark.e2e
def test_hidden_folders_of_one_name_both_survive_a_delete(corpus, test_client):
    top = _create(test_client, corpus)
    _share(test_client, corpus, top["id"], users=[("member", "edit")])
    name = _name("Reports")
    hidden = []
    for _ in range(2):
        # A folder the owner sees (it inherits), holding one they do not.
        holder = _create(test_client, corpus, by="member", parent=top["id"])
        folder = _create(test_client, corpus, by="member", parent=holder["id"], name=name)
        r = test_client.put(f"/api/dashboard-folders/{folder['id']}/inheritance", json={"limited_access": True},
                            headers=as_(corpus, "member"))
        assert r.status_code == 200, r.text
        hidden.append(folder)
    r = test_client.delete(f"/api/dashboard-folders/{top['id']}", headers=as_(corpus, "owner"))
    assert r.status_code == 200, r.text
    mine = test_client.get("/api/dashboard-folders", params={"scope": "my"}, headers=as_(corpus, "member")).json()
    tops = {f["id"]: f["name"] for f in mine["folders"]}
    assert {h["id"] for h in hidden} <= set(tops)
    assert len({tops[h["id"]].lower() for h in hidden}) == 2  # renamed apart, not a 500


@pytest.mark.e2e
def test_handing_a_folder_on_asks_before_its_new_owner_sees_a_creators_data(corpus, corpus_rows, test_client):
    folder = _create(test_client, corpus)
    aid = _creator_run_in(test_client, corpus, corpus_rows, folder["id"])
    url = f"/api/dashboard-folders/{folder['id']}/owner"
    body = {"user_id": corpus.cast.id("member")}
    r = test_client.put(url, json=body, headers=as_(corpus, "owner"))
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.audience_confirm"
    assert _opens(test_client, corpus, aid, "member") == 404
    assert test_client.put(url, json={**body, "confirm_audience": True}, headers=as_(corpus, "owner")).status_code == 200
    assert _opens(test_client, corpus, aid, "member") == 200


# ── general access: the whole organization ────────────────────────────────

def _org_access(client, corpus, folder_id, value, *, by="owner", confirm=False):
    return client.put(f"/api/dashboard-folders/{folder_id}/org-access",
                      json={"org_access": value, "confirm_audience": confirm}, headers=as_(corpus, by))


@pytest.mark.e2e
def test_general_access_lets_every_member_view_and_no_one_else(corpus, corpus_rows, test_client):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    child = _create(test_client, corpus, parent=folder["id"])
    assert _opens(test_client, corpus, aid, "member") == 404
    r = _org_access(test_client, corpus, folder["id"], "view")
    assert r.status_code == 200 and r.json()["org_access"] == "view"
    for person in ("member", "group_share", "direct_share"):
        assert _opens(test_client, corpus, aid, person) == 200, person
        caps = _caps(test_client, corpus, aid, person)
        assert "edit" not in caps and "share" not in caps, person  # view only
    # It shows at the top of everyone's Shared, and flows down to what inherits.
    shared = test_client.get("/api/dashboard-folders", params={"scope": "shared"}, headers=as_(corpus, "member")).json()
    assert {f["id"]: f["role"] for f in shared["folders"]}[folder["id"]] == "view"
    got = test_client.get(f"/api/dashboard-folders/{child['id']}", headers=as_(corpus, "member"))
    assert got.status_code == 200 and got.json()["role"] == "view"
    # Never outside the organization, nor to anyone signed out.
    assert _opens(test_client, corpus, aid, "other_org") in (403, 404)
    assert _opens(test_client, corpus, aid, "anonymous") in (401, 404)
    # The people listed keep their higher role.
    _share(test_client, corpus, folder["id"], users=[("member", "edit")])
    assert "edit" in _caps(test_client, corpus, aid, "member")
    # Back to the people listed only.
    assert _org_access(test_client, corpus, folder["id"], "none").json()["org_access"] == "none"
    assert _opens(test_client, corpus, aid, "group_share") == 404


@pytest.mark.e2e
def test_general_access_is_its_managers_and_stops_at_limited_access(corpus, corpus_rows, test_client):
    folder = _create(test_client, corpus)
    inner = _create(test_client, corpus, parent=folder["id"])
    _share(test_client, corpus, folder["id"], users=[("member", "edit")])
    r = _org_access(test_client, corpus, folder["id"], "view", by="member")
    assert r.status_code == 403
    assert _org_access(test_client, corpus, folder["id"], "public").status_code == 422
    assert _org_access(test_client, corpus, folder["id"], "view").status_code == 200
    body = test_client.get(f"/api/dashboard-folders/{inner['id']}/shares", headers=as_(corpus, "owner")).json()
    assert body["org_access"] == "none" and body["org_access_from"]["id"] == folder["id"]
    test_client.put(f"/api/dashboard-folders/{inner['id']}/inheritance", json={"limited_access": True},
                    headers=as_(corpus, "owner"))
    assert test_client.get(f"/api/dashboard-folders/{inner['id']}",
                           headers=as_(corpus, "group_share")).status_code == 404


@pytest.mark.e2e
def test_general_access_asks_before_everyone_sees_a_creators_data(corpus, corpus_rows, test_client):
    folder = _create(test_client, corpus)
    aid = _creator_run_in(test_client, corpus, corpus_rows, folder["id"])
    r = _org_access(test_client, corpus, folder["id"], "view")
    assert r.status_code == 409 and r.json()["error_code"] == "dashboard_folder.audience_confirm"
    assert r.json()["params"]["count"] >= 2
    assert _opens(test_client, corpus, aid, "member") == 404
    assert _org_access(test_client, corpus, folder["id"], "view", confirm=True).status_code == 200
    assert _opens(test_client, corpus, aid, "member") == 200


@pytest.mark.e2e
def test_an_app_user_views_a_folder_open_to_the_organization(corpus, corpus_rows, test_client, app_member):
    aid, folder = _published_in_folder(test_client, corpus, corpus_rows)
    assert _org_access(test_client, corpus, folder["id"], "view").status_code == 200
    listed = test_client.get("/api/dashboard-folders", params={"scope": "shared"}, headers=as_(corpus, app_member))
    assert folder["id"] in [f["id"] for f in listed.json()["folders"]]
    assert _opens(test_client, corpus, aid, app_member) == 200


# ── review round 3 (PR #2015) ─────────────────────────────────────────────

@pytest.mark.e2e
def test_deleting_a_folder_spares_a_subfolder_the_deleter_views_but_does_not_manage(corpus, corpus_rows, test_client):
    top = _create(test_client, corpus)
    _share(test_client, corpus, top["id"], users=[("member", "edit")])
    theirs = _create(test_client, corpus, by="member", parent=top["id"])
    test_client.put(f"/api/dashboard-folders/{theirs['id']}/inheritance", json={"limited_access": True},
                    headers=as_(corpus, "member"))
    # The deleter sees it (a view share) but does not manage it.
    _share(test_client, corpus, theirs["id"], by="member", users=[("owner", "view"), ("direct_share", "view")])
    assert test_client.get(f"/api/dashboard-folders/{theirs['id']}", headers=as_(corpus, "owner")).json()["role"] == "view"
    aid = own(corpus_rows, corpus, SIBLING, owner="member")
    publish(aid)
    assert _move(test_client, corpus, aid, theirs["id"], by="member").status_code == 200

    r = test_client.delete(f"/api/dashboard-folders/{top['id']}", headers=as_(corpus, "owner"))
    assert r.status_code == 200 and r.json()["deleted_folders"] == 1
    # Kept, with its dashboard and its people.
    got = test_client.get(f"/api/dashboard-folders/{theirs['id']}", headers=as_(corpus, "member"))
    assert got.status_code == 200 and got.json()["breadcrumbs"] == []
    assert aid in _listed(test_client, corpus, "member", filter="my", folder=theirs["id"])
    assert _opens(test_client, corpus, aid, "direct_share") == 200


@pytest.mark.e2e
def test_a_new_access_request_reaches_a_manager_who_dismissed_the_last_one(corpus, corpus_rows, test_client):
    folder = _create(test_client, corpus)
    url = f"/api/dashboard-folders/{folder['id']}/access-requests"
    assert test_client.post(url, json={}, headers=as_(corpus, "member")).status_code == 200

    def requests_in_inbox():
        body = test_client.get("/api/notifications", headers=as_(corpus, "owner")).json()
        rows = body.get("items", body) if isinstance(body, dict) else body
        return [n for n in rows if n.get("type") == "folder_access_request"]

    first = requests_in_inbox()
    assert len(first) == 1
    assert test_client.post(f"/api/notifications/{first[0]['id']}/dismiss",
                            headers=as_(corpus, "owner")).status_code in (200, 204)
    # A week later (the cooldown passed): a new request is a new notification.
    corpus_rows.engine.dispose()
    from sqlalchemy import text
    with corpus_rows.engine.begin() as conn:
        conn.execute(text("UPDATE notifications SET created_at = :t, updated_at = :t WHERE type = 'folder_access_request'"),
                     {"t": "2020-01-01 00:00:00"})
    assert test_client.post(url, json={}, headers=as_(corpus, "member")).status_code == 200
    assert len(requests_in_inbox()) == 1  # the new one (the dismissed one is out of the inbox)


@pytest.mark.e2e
def test_moving_a_dashboard_into_a_folder_needs_read_access_to_what_it_is_built_on(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, "bow_source/dash", owner="bow_unscoped")
    reads_monitoring(corpus_rows, corpus)
    publish(aid)
    folder = _create(test_client, corpus, by="bow_unscoped")
    r = _move(test_client, corpus, aid, folder["id"], by="bow_unscoped")
    assert r.status_code == 403
    assert _listed(test_client, corpus, "bow_unscoped", filter="my", folder=folder["id"]) == {}


@pytest.mark.e2e
def test_handing_a_folder_on_never_takes_its_new_owner_past_the_folder_limit(corpus, test_client, monkeypatch):
    from app.services import dashboard_folders

    monkeypatch.setattr(dashboard_folders, "MAX_FOLDERS_PER_OWNER", 2)
    _create(test_client, corpus, by="member")
    _create(test_client, corpus, by="member")
    folder = _create(test_client, corpus)
    r = test_client.put(f"/api/dashboard-folders/{folder['id']}/owner", json={"user_id": corpus.cast.id("member")},
                        headers=as_(corpus, "owner"))
    assert r.status_code == 400 and r.json()["error_code"] == "dashboard_folder.limit"
