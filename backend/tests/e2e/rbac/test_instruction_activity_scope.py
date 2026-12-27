"""The instruction changelog shows each viewer only what they may read."""

import uuid


def test_entry_changes_follow_instruction_read_access(
    test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, create_instruction,
):
    """Expanding a changelog entry lists only instructions the viewer may read.

    The entry is the one place a build is read back as instruction titles, so
    it has to agree with the instruction detail route for every viewer.
    """
    from tests.fixtures.http import auth_headers

    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    agent = sqlite_data_source(name=f"restricted_{uuid.uuid4().hex[:6]}",
                               user_token=admin["token"], org_id=org_id)
    scoped = create_instruction(
        text=f"restricted rule {uuid.uuid4().hex}", user_token=admin["token"], org_id=org_id,
        status="published", data_source_ids=[agent["id"]],
    )
    shared = create_instruction(
        text=f"org-wide rule {uuid.uuid4().hex}", user_token=admin["token"], org_id=org_id,
        status="published",
    )

    def entries(user):
        """Every instruction id any changelog entry shows this user."""
        headers = auth_headers(user["token"], org_id)
        build = test_client.get("/api/builds/main", headers=headers)
        assert build.status_code == 200, build.text
        build, seen = build.json(), {}
        while build:
            r = test_client.get(f"/api/instructions/activity/{build['id']}", headers=headers)
            assert r.status_code == 200, r.text
            body = r.json()
            for bucket in ("added", "modified", "removed"):
                assert body[f"{bucket}_total"] >= len(body[bucket])
                for row in body[bucket]:
                    seen[row["id"]] = row["label"]
            if not build.get("base_build_id"):
                break
            nxt = test_client.get(f"/api/builds/{build['base_build_id']}", headers=headers)
            build = nxt.json() if nxt.status_code == 200 else None
        return seen

    def can_read(user, instruction_id):
        r = test_client.get(f"/api/instructions/{instruction_id}",
                            headers=auth_headers(user["token"], org_id))
        return r.status_code == 200

    admin_view = entries(admin)
    assert scoped["id"] in admin_view and shared["id"] in admin_view

    for viewer in (admin, member):
        for instruction_id in entries(viewer):
            assert can_read(viewer, instruction_id), (
                "a changelog entry named an instruction its viewer cannot open"
            )
    # The member still sees the changes they are allowed to see.
    assert not can_read(member, scoped["id"])
    assert shared["id"] in entries(member)
