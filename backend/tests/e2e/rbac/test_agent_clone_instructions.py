"""Instructions when cloning an agent: copy, link (share) or leave out.

Contracts:
- Only what the source uses today moves: its instructions live on main, read
  from their approved version. Global instructions are not the agent's.
- copy: new instructions on the clone only; editing a copy leaves the source
  alone; table references point at the clone's tables.
- link: the same instruction on both agents; an edit shows on both; the clone
  gets a reference to its own table next to each table reference.
- The agent's instruction directories and placements are mirrored onto the
  clone, and the primary instruction follows.
- Shared folders (app/models/folder.py): a copy belongs to the clone alone,
  not to the source's folders; a link keeps the instruction's folders.
- Linking an instruction that is also used by an agent or folder the cloner
  doesn't manage is refused up front, and nothing is created; copying it is
  allowed. So is linking an instruction with a change waiting in an open build;
  once every change is approved or rejected, linking works, and what is left
  of their builds can't bring a closed version back.
- Changes waiting for approval come along with a copy, still waiting: the same
  review on the clone as on the source, decided on each agent separately. Ones
  the cloner may not see, or that a link can't share, are reported.
"""
import asyncio
import uuid

import pytest

from tests.e2e.rbac.test_agent_clone import _clone, _h, _tables, world  # noqa: F401  (fixture)

pytestmark = pytest.mark.e2e


def _instr(test_client, world, text, ds_ids, refs=(), actor="admin"):
    r = test_client.post("/api/instructions", json={
        "text": text, "title": text[:40], "data_source_ids": list(ds_ids), "references": list(refs),
        "status": "published",
    }, headers=_h(world[actor]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()


def _list(test_client, world, ds_id):
    r = test_client.get("/api/instructions", params={"data_source_ids": ds_id, "include_global": False, "limit": 200},
                        headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    body = r.json()
    rows = body.get("items", body.get("instructions", [])) if isinstance(body, dict) else body
    return {i["id"]: i for i in rows}


def _get(test_client, world, instruction_id):
    r = test_client.get(f"/api/instructions/{instruction_id}", headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()


def _edit(test_client, world, instruction_id, text):
    r = test_client.put(f"/api/instructions/{instruction_id}", json={"text": text},
                        headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text


def _table_ref(world, ds_id, test_client):
    t = _tables(test_client, world, ds_id)[world["target"]]
    return {"object_type": "datasource_table", "object_id": t["id"], "display_text": world["target"]}


@pytest.fixture
def with_instructions(test_client, world):
    w = world
    w["ref_instr"] = _instr(test_client, w, f"Revenue excludes refunds {uuid.uuid4().hex[:4]}", [w["agent"]["id"]],
                            refs=[_table_ref(w, w["agent"]["id"], test_client)])
    w["plain_instr"] = _instr(test_client, w, f"Answer in a short table {uuid.uuid4().hex[:4]}", [w["agent"]["id"]])
    w["global_instr"] = _instr(test_client, w, f"Global rule {uuid.uuid4().hex[:4]}", [])
    return w


def test_copy_gives_the_clone_its_own_instructions(test_client, with_instructions):
    w = with_instructions
    r = _clone(test_client, w, {"instructions": "copy"})
    assert r.status_code == 201, r.text
    clone = r.json()["data_source"]
    assert r.json()["summary"]["instructions"]["copied"] == 2

    on_clone = _list(test_client, w, clone["id"])
    texts = {i["text"] for i in on_clone.values()}
    assert texts == {w["ref_instr"]["text"], w["plain_instr"]["text"]}
    assert set(on_clone).isdisjoint({w["ref_instr"]["id"], w["plain_instr"]["id"]})
    assert w["global_instr"]["text"] not in texts

    copy_id = next(i for i, v in on_clone.items() if v["text"] == w["ref_instr"]["text"])
    copy = _get(test_client, w, copy_id)
    clone_table = _tables(test_client, w, clone["id"])[w["target"]]["id"]
    assert [ref["object_id"] for ref in copy["references"] if ref["object_type"] == "datasource_table"] == [clone_table]
    assert [d["id"] for d in copy["data_sources"]] == [clone["id"]]
    # The row points at its own first version, as after a promote.
    v = test_client.get(f"/api/instructions/{copy_id}/versions/{copy['current_version_id']}",
                        headers=_h(w["admin"]["token"], w["org_id"]))
    assert v.status_code == 200, v.text
    assert v.json()["version_number"] == 1 and v.json()["data_source_ids"] == [clone["id"]]

    # Independent from now on.
    _edit(test_client, w, copy_id, "Changed on the clone only")
    assert _get(test_client, w, w["ref_instr"]["id"])["text"] == w["ref_instr"]["text"]


def _main_base_version(instruction_id):
    """What main's change to the instruction was written against (the
    reviewer's diff baseline). Not exposed by the API."""
    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.build_content import BuildContent
    from app.models.instruction_build import InstructionBuild

    async def _read():
        async with async_session_maker() as db:
            return (await db.execute(
                select(BuildContent.base_version_id)
                .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
                .where(InstructionBuild.is_main.is_(True), BuildContent.instruction_id == instruction_id)
            )).scalar()
    return asyncio.run(_read())


@pytest.mark.per_request_loop
def test_link_does_not_number_a_version_that_is_being_written(test_client, with_instructions):
    """A git sync writes its versions in one long transaction."""
    from app.models.instruction_version import InstructionVersion
    from app.services.instruction_version_service import InstructionVersionService
    from app.settings.database import create_async_session_factory
    w = with_instructions
    iid = w["ref_instr"]["id"]

    async def scenario():
        async with create_async_session_factory()() as sync:
            if sync.bind.dialect.name != "postgresql":
                pytest.skip("SQLite has one writer at a time")
            number = await InstructionVersionService().get_next_version_number(sync, iid)
            sync.add(InstructionVersion(instruction_id=iid, version_number=number, text="Synced.", content_hash="synced"))
            await sync.flush()
            during = await asyncio.wait_for(asyncio.to_thread(_clone, test_client, w, {"instructions": "link"}), 20)
            await sync.commit()
        return during

    during = asyncio.run(scenario())
    assert (during.status_code, during.json()["detail"]["code"]) == (409, "instructions_changed"), during.text
    after = _clone(test_client, w, {"instructions": "link"})
    assert after.status_code == 201, after.text


def test_link_shares_the_same_instructions_with_the_clone(test_client, with_instructions):
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    old_version_id = _get(test_client, w, w["ref_instr"]["id"])["current_version_id"]
    old_number = test_client.get(f"/api/instructions/{w['ref_instr']['id']}/versions/{old_version_id}",
                                 headers=h).json()["version_number"]
    r = _clone(test_client, w, {"instructions": "link"})
    assert r.status_code == 201, r.text
    clone = r.json()["data_source"]
    assert r.json()["summary"]["instructions"]["linked"] == 2

    on_clone = _list(test_client, w, clone["id"])
    assert {w["ref_instr"]["id"], w["plain_instr"]["id"]} <= set(on_clone)
    shared = _get(test_client, w, w["ref_instr"]["id"])
    assert {d["id"] for d in shared["data_sources"]} == {w["agent"]["id"], clone["id"]}
    table_refs = {ref["object_id"] for ref in shared["references"] if ref["object_type"] == "datasource_table"}
    assert table_refs == {_tables(test_client, w, w["agent"]["id"])[w["target"]]["id"],
                          _tables(test_client, w, clone["id"])[w["target"]]["id"]}

    # The live version (what the agent context reads) names the clone and its table.
    v = test_client.get(f"/api/instructions/{shared['id']}/versions/{shared['current_version_id']}",
                        headers=_h(w["admin"]["token"], w["org_id"]))
    assert v.status_code == 200, v.text
    assert clone["id"] in v.json()["data_source_ids"]
    assert v.json()["version_number"] == old_number + 1
    assert _main_base_version(shared["id"]) == old_version_id
    assert _tables(test_client, w, clone["id"])[w["target"]]["id"] in {
        ref["object_id"] for ref in v.json()["references_json"] or []}

    _edit(test_client, w, w["ref_instr"]["id"], "Edited once, seen by both")
    assert _list(test_client, w, clone["id"])[w["ref_instr"]["id"]]["text"] == "Edited once, seen by both"


def test_none_leaves_the_clone_without_the_source_instructions(test_client, with_instructions):
    w = with_instructions
    clone = _clone(test_client, w, {"instructions": "none"}).json()["data_source"]
    assert _list(test_client, w, clone["id"]) == {}
    assert w["ref_instr"]["id"] in _list(test_client, w, w["agent"]["id"])


def test_an_unapproved_edit_does_not_travel_with_the_copy(test_client, with_instructions):
    """The copy takes the approved (main) version. Direct write: the row-level
    pending edit is what a suggester's change leaves behind, which the API only
    produces through an LLM-driven review flow."""
    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.instruction import Instruction

    w = with_instructions

    async def _pending():
        async with async_session_maker() as db:
            await db.execute(update(Instruction).where(Instruction.id == w["plain_instr"]["id"])
                             .values(text="NOT APPROVED YET"))
            await db.commit()
    asyncio.run(_pending())
    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    texts = {i["text"] for i in _list(test_client, w, clone["id"]).values()}
    assert w["plain_instr"]["text"] in texts and "NOT APPROVED YET" not in texts


def test_linking_syncs_the_row_to_the_live_version_like_a_promote(test_client, with_instructions):
    """Link gives the instruction a new live version; the row follows it, as
    promote_build does, so readers of the row and of the version agree."""
    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.instruction import Instruction

    w = with_instructions

    async def _drift():
        async with async_session_maker() as db:
            await db.execute(update(Instruction).where(Instruction.id == w["plain_instr"]["id"])
                             .values(text="ROW ONLY", title="ROW ONLY"))
            await db.commit()
    asyncio.run(_drift())
    assert _clone(test_client, w, {"instructions": "link"}).status_code == 201
    row = _get(test_client, w, w["plain_instr"]["id"])
    v = test_client.get(f"/api/instructions/{row['id']}/versions/{row['current_version_id']}",
                        headers=_h(w["admin"]["token"], w["org_id"])).json()
    assert row["text"] == v["text"] == w["plain_instr"]["text"]
    assert row["title"] == v["title"] == w["plain_instr"]["title"]


def test_folders_and_the_primary_instruction_follow_the_clone(test_client, with_instructions):
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    parent = test_client.post("/api/instructions/directories", json={"name": "Finance", "data_source_id": w["agent"]["id"]},
                              headers=h).json()
    child = test_client.post("/api/instructions/directories",
                             json={"name": "Refunds", "data_source_id": w["agent"]["id"], "parent_id": parent["id"]},
                             headers=h).json()
    r = test_client.put(f"/api/instructions/{w['ref_instr']['id']}/directory", json={"directory_id": child["id"]}, headers=h)
    assert r.status_code == 200, r.text
    r = test_client.put(f"/api/data_sources/{w['agent']['id']}", json={"primary_instruction_id": w["plain_instr"]["id"]}, headers=h)
    assert r.status_code == 200, r.text

    for mode in ("copy", "link"):
        clone = _clone(test_client, w, {"instructions": mode}).json()["data_source"]
        tree = test_client.get("/api/instructions/directories", params={"data_source_id": clone["id"]}, headers=h).json()
        dirs = {d["name"]: d for d in tree["directories"]}
        assert set(dirs) == {"Finance", "Refunds"} and dirs["Refunds"]["parent_id"] == dirs["Finance"]["id"]
        placed = {p["instruction_id"] for p in tree["placements"] if p["directory_id"] == dirs["Refunds"]["id"]}
        on_clone = _list(test_client, w, clone["id"])
        expected = next(i for i, v in on_clone.items() if v["text"] == w["ref_instr"]["text"])
        assert placed == {expected}
        primary = test_client.get(f"/api/data_sources/{clone['id']}", headers=h).json()["primary_instruction_id"]
        assert on_clone[primary]["text"] == w["plain_instr"]["text"]
        # The source's folders are untouched.
        src_tree = test_client.get("/api/instructions/directories", params={"data_source_id": w["agent"]["id"]}, headers=h).json()
        assert {d["id"] for d in src_tree["directories"]} == {parent["id"], child["id"]}


def test_linking_an_instruction_shared_with_an_agent_you_dont_manage_is_refused(
    test_client, with_instructions, grant_resource, sqlite_data_source,
):
    w = with_instructions
    other = sqlite_data_source(name=f"Legal {uuid.uuid4().hex[:4]}", user_token=w["admin"]["token"], org_id=w["org_id"])
    shared = _instr(test_client, w, f"Shared with legal {uuid.uuid4().hex[:4]}", [w["agent"]["id"], other["id"]])
    # The manager may clone (manage on the agent + build on its connections)…
    for conn in (w["sql"], w["api"]):
        r = grant_resource(resource_type="connection", resource_id=conn, principal_type="user",
                           principal_id=w["manager"]["user_id"], permissions=["create_data_sources"],
                           user_token=w["admin"]["token"], org_id=w["org_id"])
        assert r.status_code in (200, 201), r.text
    before = test_client.get("/api/data_sources", headers=_h(w["admin"]["token"], w["org_id"])).json()

    # …but does not manage Legal, which also uses one of the instructions.
    r = _clone(test_client, w, {"instructions": "link"}, actor="manager")
    assert r.status_code == 403, r.text
    assert shared["title"] in str(r.json())
    after = test_client.get("/api/data_sources", headers=_h(w["admin"]["token"], w["org_id"])).json()
    assert {d["id"] for d in after} == {d["id"] for d in before}
    assert {d["id"] for d in _get(test_client, w, shared["id"])["data_sources"]} == {w["agent"]["id"], other["id"]}

    r = _clone(test_client, w, {"instructions": "copy"}, actor="manager")
    assert r.status_code == 201, r.text
    assert r.json()["summary"]["instructions"]["copied"] == 3


@pytest.mark.parametrize("submitted", [False, True])
def test_linking_an_instruction_with_a_change_waiting_in_a_build_is_refused(test_client, with_instructions, submitted):
    """Linking gives the instruction a new version; a waiting change was made on
    the old one and would drop the clone when promoted. Refused up front, by
    name, and nothing is created; copying is still allowed."""
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    build = test_client.post("/api/builds", json={"source": "user"}, headers=h)
    assert build.status_code == 200, build.text
    build_id = build.json()["id"]
    r = test_client.put(f"/api/instructions/{w['plain_instr']['id']}",
                        json={"text": "Answer in a long table", "target_build_id": build_id}, headers=h)
    assert r.status_code == 200, r.text
    if submitted:
        assert test_client.post(f"/api/builds/{build_id}/submit", headers=h).status_code == 200
    before = {d["id"] for d in test_client.get("/api/data_sources", headers=h).json()}

    r = _clone(test_client, w, {"instructions": "link"})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "instructions_pending"
    assert detail["instructions"] == [w["plain_instr"]["title"]]
    assert {d["id"] for d in test_client.get("/api/data_sources", headers=h).json()} == before

    r = _clone(test_client, w, {"instructions": "copy"})
    assert r.status_code == 201, r.text


@pytest.mark.parametrize("verdict", ["accept", "reject"])
def test_an_instruction_can_be_linked_once_its_changes_are_decided(test_client, with_instructions, verdict):
    """The verdict closes the change, not its build: that stays open, here with
    another instruction's change still waiting in it."""
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    iid = w["plain_instr"]["id"]
    build_id = test_client.post("/api/builds", json={"source": "user"}, headers=h).json()["id"]
    for i, text in ((iid, w["plain_instr"]["text"].replace("short", "wide").replace("Answer", "Reply")),
                    (w["global_instr"]["id"], "Another rule")):
        r = test_client.put(f"/api/instructions/{i}", json={"text": text, "target_build_id": build_id}, headers=h)
        assert r.status_code == 200, r.text
    assert test_client.post(f"/api/builds/{build_id}/submit", headers=h).status_code == 200

    def _review():
        return test_client.get(f"/api/instructions/{iid}/review-hunks", headers=h).json()

    def _decide(count):
        review = _review()
        hunks = [{"build_id": s["build_id"], "hunk_key": x["key"]} for s in review["suggestions"] for x in s["hunks"]]
        assert len(hunks) >= count
        r = test_client.post(f"/api/instructions/{iid}/hunks/{verdict}-all", json={
            "against_main_build_id": review["main_build_id"], "against_main_version_id": review["main_version_id"],
            "hunks": hunks[:count]}, headers=h)
        assert r.status_code == 200, r.text

    # Half decided is still waiting.
    _decide(1)
    assert _clone(test_client, w, {"instructions": "link"}).status_code == 409
    _decide(1)
    assert _review()["suggestions"] == []
    text = _review()["main_text"]

    r = _clone(test_client, w, {"instructions": "link"})
    assert r.status_code == 201, r.text
    clone = r.json()["data_source"]
    linked = _get(test_client, w, iid)["current_version_id"]
    assert _review()["suggestions"] == []

    # Publishing the rest of the old build leaves the linked instruction alone.
    r = test_client.post(f"/api/builds/{build_id}/publish", headers=h)
    assert r.status_code == 200, r.text
    assert _get(test_client, w, w["global_instr"]["id"])["text"] == "Another rule"
    after = _get(test_client, w, iid)
    assert (after["text"], after["current_version_id"]) == (text, linked)
    v = test_client.get(f"/api/instructions/{iid}/versions/{linked}", headers=h).json()
    assert clone["id"] in v["data_source_ids"]


def test_a_copy_takes_the_rows_labels_and_its_versions_category(test_client, with_instructions):
    """Labels live on the row (a label edit makes no version); every other
    field comes from the approved version, the category too, so the copy's
    row and its version 1 agree."""
    import asyncio

    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.instruction import Instruction
    from app.models.instruction_version import InstructionVersion

    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    label = test_client.post("/api/instructions/labels", json={"name": f"Finance {uuid.uuid4().hex[:4]}"}, headers=h)
    assert label.status_code == 200, label.text
    r = test_client.put("/api/instructions/bulk", json={"ids": [w["plain_instr"]["id"]],
                                                        "add_label_ids": [label.json()["id"]]}, headers=h)
    assert r.status_code == 200, r.text
    version_id = _get(test_client, w, w["plain_instr"]["id"])["current_version_id"]

    async def _drift():
        async with async_session_maker() as db:
            await db.execute(update(InstructionVersion).where(InstructionVersion.id == version_id)
                             .values(category_ids=["metrics"]))
            await db.execute(update(Instruction).where(Instruction.id == w["plain_instr"]["id"])
                             .values(category="general"))
            await db.commit()
    asyncio.run(_drift())

    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    copy_id = next(i for i, v in _list(test_client, w, clone["id"]).items() if v["text"] == w["plain_instr"]["text"])
    copy = _get(test_client, w, copy_id)
    assert [lbl["id"] for lbl in copy["labels"]] == [label.json()["id"]]
    assert copy["category"] == "metrics"


def test_a_draft_opened_before_the_link_does_not_bring_the_old_version_back(test_client, with_instructions):
    """A draft copied from main before the link holds the old version as an
    unchanged row; the next edit reuses that draft and promotes it. The link
    moves those rows onto the new version, so the live version keeps naming
    the clone."""
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    assert test_client.post("/api/builds", json={"source": "user"}, headers=h).status_code == 200
    clone = _clone(test_client, w, {"instructions": "link"}).json()["data_source"]
    linked_version = _get(test_client, w, w["ref_instr"]["id"])["current_version_id"]

    r = test_client.put(f"/api/instructions/{w['global_instr']['id']}", json={"text": "Unrelated edit"}, headers=h)
    assert r.status_code == 200, r.text
    after = _get(test_client, w, w["ref_instr"]["id"])
    assert after["current_version_id"] == linked_version
    v = test_client.get(f"/api/instructions/{after['id']}/versions/{after['current_version_id']}", headers=h).json()
    assert clone["id"] in v["data_source_ids"]


# ── folders ────────────────────────────────────────────────────────────────

def _folder_links(instruction_id):
    """(folder ids linked to the instruction, folder ids its current version names, its scope mode)."""
    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.folder import folder_instructions
    from app.models.instruction import Instruction
    from app.models.instruction_version import InstructionVersion

    async def _read():
        async with async_session_maker() as db:
            linked = sorted((await db.execute(select(folder_instructions.c.folder_id)
                             .where(folder_instructions.c.instruction_id == instruction_id))).scalars().all())
            inst = await db.get(Instruction, instruction_id)
            v = await db.get(InstructionVersion, inst.current_version_id)
            return linked, sorted(v.folder_ids or []), inst.scope_mode
    return asyncio.run(_read())


@pytest.fixture
def in_a_folder(test_client, with_instructions):
    """One of the source's instructions is also attached to a folder."""
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    folder = test_client.post("/api/folders", json={"name": f"Finance {uuid.uuid4().hex[:4]}"}, headers=h)
    assert folder.is_success, folder.text
    fid = folder.json()["id"]
    r = test_client.put(f"/api/folders/{fid}/knowledge/instructions/{w['plain_instr']['id']}", headers=h)
    assert r.is_success, r.text
    assert _folder_links(w["plain_instr"]["id"])[0] == [fid]
    return {**w, "folder": fid}


def test_a_copy_belongs_to_the_clone_alone_not_to_the_source_folders(test_client, in_a_folder):
    w = in_a_folder
    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    copies = _list(test_client, w, clone["id"])
    [copy_id] = [i for i, row in copies.items() if row["text"] == w["plain_instr"]["text"]]
    linked, versioned, mode = _folder_links(copy_id)
    assert linked == [] and versioned == []
    assert mode == _folder_links(w["plain_instr"]["id"])[2]
    # The source's instruction keeps its folder.
    assert _folder_links(w["plain_instr"]["id"])[0] == [w["folder"]]


def test_linking_keeps_the_instruction_folders(test_client, in_a_folder):
    w = in_a_folder
    clone = _clone(test_client, w, {"instructions": "link"}).json()["data_source"]
    assert w["plain_instr"]["id"] in _list(test_client, w, clone["id"])
    # The new live version names the same folders, so a later promote moves nothing.
    assert _folder_links(w["plain_instr"]["id"])[:2] == ([w["folder"]], [w["folder"]])


def test_linking_an_instruction_in_a_folder_you_dont_manage_is_refused(test_client, in_a_folder, grant_resource):
    w = in_a_folder
    for conn in (w["sql"], w["api"]):
        r = grant_resource(resource_type="connection", resource_id=conn, principal_type="user",
                           principal_id=w["manager"]["user_id"], permissions=["create_data_sources"],
                           user_token=w["admin"]["token"], org_id=w["org_id"])
        assert r.status_code in (200, 201), r.text
    r = _clone(test_client, w, {"instructions": "link"}, actor="manager")
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "instructions_unmanaged"
    assert w["plain_instr"]["title"] in str(r.json())
    assert _clone(test_client, w, {"instructions": "copy"}, actor="manager").status_code == 201


def test_a_link_version_takes_the_rows_current_labels(test_client, with_instructions):
    """Labels live on the row (editing them makes no version): the link's
    new version records the labels the instruction has now, as a copy does."""
    from app.dependencies import async_session_maker
    from app.models.instruction_version import InstructionVersion

    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    label = test_client.post("/api/instructions/labels", json={"name": f"Ops {uuid.uuid4().hex[:4]}"}, headers=h)
    assert label.status_code == 200, label.text
    before = _get(test_client, w, w["plain_instr"]["id"])["current_version_id"]
    r = test_client.put("/api/instructions/bulk", json={"ids": [w["plain_instr"]["id"]],
                                                        "add_label_ids": [label.json()["id"]]}, headers=h)
    assert r.status_code == 200, r.text

    async def _labels(version_id):
        async with async_session_maker() as db:
            return (await db.get(InstructionVersion, version_id)).label_ids or []
    assert label.json()["id"] not in asyncio.run(_labels(before))

    _clone(test_client, w, {"instructions": "link"})
    after = _get(test_client, w, w["plain_instr"]["id"])["current_version_id"]
    assert after != before
    assert asyncio.run(_labels(after)) == [label.json()["id"]]


def test_a_copy_that_mentions_the_source_mentions_the_clone(test_client, with_instructions):
    w = with_instructions
    name = w["agent"]["name"]
    text = f"For @{name} revenue, use net amounts {uuid.uuid4().hex[:4]}"
    _instr(test_client, w, text, [w["agent"]["id"]])
    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    copies = [i for i in _list(test_client, w, clone["id"]).values() if "use net amounts" in i["text"]]
    assert [c["text"] for c in copies] == [text.replace(f"@{name}", f'@"{clone["name"]}"')]
    # The version holds the same text as the row.
    v = test_client.get(f"/api/instructions/{copies[0]['id']}/versions/{_get(test_client, w, copies[0]['id'])['current_version_id']}",
                        headers=_h(w["admin"]["token"], w["org_id"]))
    assert v.json()["text"] == copies[0]["text"]


# ── changes waiting for approval ───────────────────────────────────────────

def _suggest_edit(test_client, w, instruction_id, text):
    """An edit that waits in a build of its own."""
    h = _h(w["admin"]["token"], w["org_id"])
    build_id = test_client.post("/api/builds", json={"source": "user"}, headers=h).json()["id"]
    r = test_client.put(f"/api/instructions/{instruction_id}", json={"text": text, "target_build_id": build_id}, headers=h)
    assert r.status_code == 200, r.text
    assert test_client.post(f"/api/builds/{build_id}/submit", headers=h).status_code == 200
    return build_id


def _suggest_new(w, text):
    """A new instruction the AI suggested for the source, never approved."""
    from types import SimpleNamespace

    from app.ai.tools.implementations.create_instruction import CreateInstructionTool
    from app.dependencies import async_session_maker
    from tests.e2e.test_instruction_stale_base import _open_ai_draft

    async def _run():
        build_id = await _open_ai_draft(w["org_id"], w["admin"]["user_id"])
        async with async_session_maker() as db:
            ctx = {"db": db, "user": SimpleNamespace(id=w["admin"]["user_id"]), "mode": "training",
                   "organization": SimpleNamespace(id=w["org_id"]), "training_build_id": build_id,
                   "report": SimpleNamespace(id=str(uuid.uuid4()),
                                             data_sources=[SimpleNamespace(id=w["agent"]["id"])])}
            async for evt in CreateInstructionTool().run_stream(
                {"text": text, "category": "general", "confidence": 0.9, "evidence": "User confirmed."}, ctx,
            ):
                assert evt.type != "tool.error", evt.payload
                if evt.type == "tool.end":
                    return evt.payload["output"]
    out = asyncio.run(_run())
    assert out["success"], out
    return str(out["instruction_id"])


def _review(test_client, w, instruction_id):
    r = test_client.get(f"/api/instructions/{instruction_id}/review-hunks", headers=_h(w["admin"]["token"], w["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()


def _shape(review):
    """A review without its ids: what the reviewer reads."""
    return [review["main_text"], [(s["source"], s["evidence"], [(h["before"], h["after"]) for h in s["hunks"]])
                                  for s in review["suggestions"]]]


def _pending(test_client, w, ds_id):
    """{text: id} of the agent's instructions with a change waiting."""
    r = test_client.get("/api/instructions", params={
        "data_source_ids": ds_id, "include_global": False, "limit": 200, "pending_only": True, "include_own": True,
        "include_drafts": True}, headers=_h(w["admin"]["token"], w["org_id"]))
    assert r.status_code == 200, r.text
    return {i["text"]: i["id"] for i in r.json()["items"]}


def _decide(test_client, w, instruction_id, verdict):
    review = _review(test_client, w, instruction_id)
    body = {"against_main_build_id": review["main_build_id"], "against_main_version_id": review["main_version_id"],
            "hunks": [{"build_id": s["build_id"], "hunk_key": h["key"]} for s in review["suggestions"] for h in s["hunks"]]}
    r = test_client.post(f"/api/instructions/{instruction_id}/hunks/{verdict}-all", json=body,
                         headers=_h(w["admin"]["token"], w["org_id"]))
    assert r.status_code == 200, r.text


def _copy_of(test_client, w, clone_id, text):
    return next(i for i, v in _list(test_client, w, clone_id).items() if v["text"] == text)


def test_waiting_changes_wait_on_the_clone_too_and_are_decided_separately(test_client, with_instructions):
    w = with_instructions
    live = w["plain_instr"]
    # Two suggestions on one instruction, the live text moving on in between.
    _suggest_edit(test_client, w, live["id"], live["text"].replace("short", "wide"))
    moved = "Always: " + live["text"]
    _edit(test_client, w, live["id"], moved)
    _suggest_edit(test_client, w, live["id"], moved + " sorted by date")
    new_id = _suggest_new(w, "Quote amounts in thousands")
    before = {i: _shape(_review(test_client, w, i)) for i in (live["id"], new_id)}
    assert len(before[live["id"]][1]) == 2 and len(before[new_id][1]) == 1

    r = _clone(test_client, w, {"instructions": "copy"})
    assert r.status_code == 201, r.text
    clone = r.json()["data_source"]
    summary = r.json()["summary"]["instructions"]
    assert (summary["copied"], summary["pending"], summary["skipped"]) == (2, 2, [])

    live_copy = _copy_of(test_client, w, clone["id"], moved)
    new_copy = _pending(test_client, w, clone["id"])["Quote amounts in thousands"]
    # As many as on the source (whose row already shows the edit; the copy's shows the live text).
    assert len(_pending(test_client, w, clone["id"])) == len(_pending(test_client, w, w["agent"]["id"])) == 2
    assert new_copy != new_id
    assert _shape(_review(test_client, w, live_copy)) == before[live["id"]]
    assert _shape(_review(test_client, w, new_copy)) == before[new_id]

    # Approved on the clone, still waiting on the source; and the other way.
    _decide(test_client, w, live_copy, "accept")
    text = _get(test_client, w, live_copy)["text"]
    assert text.startswith("Always: ") and "a wide table" in text and "sorted by date" in text
    assert _get(test_client, w, live_copy)["status"] == "published"
    assert {i: _shape(_review(test_client, w, i)) for i in before} == before
    _decide(test_client, w, new_id, "reject")
    assert _shape(_review(test_client, w, new_copy)) == before[new_id]
    _decide(test_client, w, new_copy, "accept")
    copy = _get(test_client, w, new_copy)
    assert copy["status"] == "published" and [d["id"] for d in copy["data_sources"]] == [clone["id"]]
    assert _pending(test_client, w, clone["id"]) == {}


def test_a_later_edit_does_not_ride_along_with_the_clones_waiting_changes(test_client, with_instructions):
    """An ordinary save reuses the open draft build; the clone's waiting builds
    must not be picked up (and published) by it."""
    w = with_instructions
    _suggest_new(w, "Quote amounts in thousands")
    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    waiting = _pending(test_client, w, clone["id"])
    assert waiting
    _edit(test_client, w, w["global_instr"]["id"], "Unrelated edit")
    assert _pending(test_client, w, clone["id"]) == waiting


def test_a_decided_change_does_not_come_back_on_the_clone(test_client, with_instructions):
    """Rejected hunks stay rejected, also when the text names the source agent
    (the mention, and with it the hunk's key, changes on the copy)."""
    w = with_instructions
    name = w["agent"]["name"]
    base = f"In @{name} use net amounts for revenue and round every number"
    rejected = _instr(test_client, w, "Never show drafts", [w["agent"]["id"]])
    _suggest_edit(test_client, w, rejected["id"], "Never show drafts or tests")
    _decide(test_client, w, rejected["id"], "reject")
    half = _instr(test_client, w, base, [w["agent"]["id"]])
    _suggest_edit(test_client, w, half["id"], base.replace("net", "gross").replace("every", "each"))
    review = _review(test_client, w, half["id"])
    [suggestion] = review["suggestions"]
    first, second = suggestion["hunks"]
    r = test_client.post(f"/api/instructions/{half['id']}/hunks/reject", json={
        "build_id": suggestion["build_id"], "hunk_key": first["key"],
        "against_main_build_id": review["main_build_id"], "against_main_version_id": review["main_version_id"],
    }, headers=_h(w["admin"]["token"], w["org_id"]))
    assert r.status_code == 200, r.text

    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    [copy_id] = _pending(test_client, w, clone["id"]).values()
    [on_clone] = _review(test_client, w, copy_id)["suggestions"]
    assert [(h["before"], h["after"]) for h in on_clone["hunks"]] == [(second["before"], second["after"])]


def test_a_waiting_instruction_keeps_its_place_and_can_stay_primary(test_client, with_instructions):
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    new_id = _suggest_new(w, "Quote amounts in thousands")
    d = test_client.post("/api/instructions/directories", json={"name": "Amounts", "data_source_id": w["agent"]["id"]},
                         headers=h).json()
    r = test_client.put(f"/api/instructions/{new_id}/directory", json={"directory_id": d["id"]}, headers=h)
    assert r.status_code == 200, r.text

    def _primary(instruction_id):
        r = test_client.put(f"/api/data_sources/{w['agent']['id']}", json={"primary_instruction_id": instruction_id}, headers=h)
        assert r.status_code == 200, r.text
        clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
        return clone, test_client.get(f"/api/data_sources/{clone['id']}", headers=h).json()["primary_instruction_id"]

    clone, primary = _primary(new_id)
    [copy_id] = _pending(test_client, w, clone["id"]).values()
    tree = test_client.get("/api/instructions/directories", params={"data_source_id": clone["id"]}, headers=h).json()
    assert [d["name"] for d in tree["directories"]] == ["Amounts"]
    assert [p["instruction_id"] for p in tree["placements"]] == [copy_id]
    assert primary == copy_id
    # A global instruction isn't copied: both agents point at the same one.
    assert _primary(w["global_instr"]["id"])[1] == w["global_instr"]["id"]


def test_waiting_changes_that_stay_behind_are_reported(test_client, with_instructions, grant_resource):
    """A link shares live instructions only; and a change the cloner may not
    see is counted, never named. Direct write: is_seen=False has no API."""
    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.instruction import Instruction

    w = with_instructions
    new_id = _suggest_new(w, "Quote amounts in thousands")
    skipped = _clone(test_client, w, {"instructions": "link"}).json()["summary"]["instructions"]["skipped"]
    assert [(s["id"], s["reason"]) for s in skipped] == [(new_id, "pending_not_shared")]

    async def _hide():
        async with async_session_maker() as db:
            await db.execute(update(Instruction).where(Instruction.id == new_id).values(is_seen=False))
            await db.commit()
    asyncio.run(_hide())
    for conn in (w["sql"], w["api"]):
        r = grant_resource(resource_type="connection", resource_id=conn, principal_type="user",
                           principal_id=w["manager"]["user_id"], permissions=["create_data_sources"],
                           user_token=w["admin"]["token"], org_id=w["org_id"])
        assert r.status_code in (200, 201), r.text
    r = _clone(test_client, w, {"instructions": "copy"}, actor="manager")
    assert r.status_code == 201, r.text
    part = r.json()["summary"]["instructions"]
    assert part["pending"] == 0
    assert [(s["id"], s["name"], s["reason"]) for s in part["skipped"]] == [("", None, "pending_hidden")]
    assert "Quote amounts" not in r.text and new_id not in r.text


def test_a_decided_hunk_stays_decided_when_the_copy_splits_the_change_differently(test_client, with_instructions):
    """A suggestion that drops the @mention of the source is one hunk more on
    the source than on the copy (where the mention is the clone's, shorter,
    name), so decisions can't be carried over by counting hunks."""
    w = with_instructions
    name = w["agent"]["name"]  # "Sales Ops <id>"
    base = f'In @"{name}" round every number'
    half = _instr(test_client, w, base, [w["agent"]["id"]])
    _suggest_edit(test_client, w, half["id"], "In Ops round each number")
    review = _review(test_client, w, half["id"])
    [suggestion] = review["suggestions"]
    wording = next(h for h in suggestion["hunks"] if (h["before"], h["after"]) == ("every", "each"))
    r = test_client.post(f"/api/instructions/{half['id']}/hunks/reject", json={
        "build_id": suggestion["build_id"], "hunk_key": wording["key"],
        "against_main_build_id": review["main_build_id"], "against_main_version_id": review["main_version_id"],
    }, headers=_h(w["admin"]["token"], w["org_id"]))
    assert r.status_code == 200, r.text
    on_source = [(x["before"], x["after"]) for x in _review(test_client, w, half["id"])["suggestions"][0]["hunks"]]
    assert on_source and ("every", "each") not in on_source

    clone = _clone(test_client, w, {"instructions": "copy", "name": f"Finance{uuid.uuid4().hex[:6]}"}).json()["data_source"]
    [copy_id] = _pending(test_client, w, clone["id"]).values()
    [on_clone] = _review(test_client, w, copy_id)["suggestions"]
    shown = [(h["before"], h["after"]) for h in on_clone["hunks"]]
    # Still something to review (the mention), but not what was turned down.
    assert shown and ("every", "each") not in shown


def test_only_changes_the_source_announced_are_announced_on_the_clone(test_client, with_instructions):
    """A copied change waits on the clone either way. It gets an item in the
    Review feed only if the source's has one: a draft still being written was
    never put up for review."""
    w = with_instructions
    h = _h(w["admin"]["token"], w["org_id"])
    put_up = _suggest_edit(test_client, w, w["plain_instr"]["id"], w["plain_instr"]["text"] + " sorted by date")
    drafted = _instr(test_client, w, "Never show test accounts", [w["agent"]["id"]])
    draft_id = test_client.post("/api/builds", json={"source": "user"}, headers=h).json()["id"]
    r = test_client.put(f"/api/instructions/{drafted['id']}",
                        json={"text": "Never show test or demo accounts", "target_build_id": draft_id}, headers=h)
    assert r.status_code == 200, r.text

    # The feed item a non-admin's submit leaves. Called directly: every user of
    # this fixture who may open a build may also publish it, so none is left.
    async def _announce():
        from app.dependencies import async_session_maker
        from app.models.instruction_build import InstructionBuild
        from app.services.review_producers import emit_instruction_suggestions_for_build

        async with async_session_maker() as db:
            await emit_instruction_suggestions_for_build(db, w["org_id"], await db.get(InstructionBuild, put_up))
            await db.commit()
    asyncio.run(_announce())

    def _feed(agent_id):
        r = test_client.get("/api/review", params={"agent_id": agent_id, "type": "instruction_suggestion"}, headers=h)
        assert r.status_code == 200, r.text
        return {i["subject"]["instruction_id"] for i in r.json()["items"]}

    assert _feed(w["agent"]["id"]) == {w["plain_instr"]["id"]}
    clone = _clone(test_client, w, {"instructions": "copy"}).json()["data_source"]
    waiting = _pending(test_client, w, clone["id"])
    assert len(waiting) == 2
    assert _feed(clone["id"]) == {waiting[w["plain_instr"]["text"]]}


def test_a_decision_about_the_mention_itself_stays_decided_on_the_clone(test_client, with_instructions):
    """A suggestion that turns the @mention of the source into plain text is
    one hunk on the source ("@" removed) and several on the copy, where the
    mention reads as the clone's name. Turned down once, all of them are."""
    w = with_instructions
    name = w["agent"]["name"]
    base = f"For @{name} round every number"
    half = _instr(test_client, w, base, [w["agent"]["id"]])
    _suggest_edit(test_client, w, half["id"], f"For {name} round each number")
    review = _review(test_client, w, half["id"])
    [suggestion] = review["suggestions"]
    unmention = next(h for h in suggestion["hunks"] if (h["before"], h["after"]) != ("every", "each"))
    r = test_client.post(f"/api/instructions/{half['id']}/hunks/reject", json={
        "build_id": suggestion["build_id"], "hunk_key": unmention["key"],
        "against_main_build_id": review["main_build_id"], "against_main_version_id": review["main_version_id"],
    }, headers=_h(w["admin"]["token"], w["org_id"]))
    assert r.status_code == 200, r.text
    assert [(x["before"], x["after"]) for x in _review(test_client, w, half["id"])["suggestions"][0]["hunks"]] == [
        ("every", "each")]

    clone = _clone(test_client, w, {"instructions": "copy", "name": f"Finance team {uuid.uuid4().hex[:6]}"}).json()["data_source"]
    [copy_id] = _pending(test_client, w, clone["id"]).values()
    [on_clone] = _review(test_client, w, copy_id)["suggestions"]
    assert [(h["before"], h["after"]) for h in on_clone["hunks"]] == [("every", "each")]


def test_editing_an_agents_primary_instruction_answers_with_the_instruction(test_client, world):
    """The edit answers with the saved instruction when the instruction is its agent's primary one.

    Reading the agent back reads its primary instruction, which is the row
    being answered with; that second read must not leave it half loaded.
    """
    h = _h(world["admin"]["token"], world["org_id"])
    made = _instr(test_client, world, "Round money to whole dollars.", [world["agent"]["id"]])
    r = test_client.put(f"/api/data_sources/{world['agent']['id']}", json={"primary_instruction_id": made["id"]}, headers=h)
    assert r.status_code == 200, r.text

    r = test_client.put(f"/api/instructions/{made['id']}", json={
        "title": "Written then edited", "text": "Round money to whole dollars.", "references": [],
    }, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Written then edited"
    assert [d["id"] for d in r.json()["data_sources"]] == [world["agent"]["id"]]
    assert _get(test_client, world, made["id"])["title"] == "Written then edited"
