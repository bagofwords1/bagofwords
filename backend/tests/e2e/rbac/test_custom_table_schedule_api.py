"""A custom table's schedule, through the API: a flexible cron (what the
picker writes) or none at all -- loaded once, then only on "Refresh now"."""
import sqlite3
import uuid

import pytest

WAIT = {"wait": True}


@pytest.fixture
def shop(tmp_path, test_client, create_user, login_user, whoami, create_connection):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    db_path = tmp_path / f"shop_{uuid.uuid4().hex[:8]}.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?)", [(i, i * 10) for i in range(1, 6)])
    con.commit()
    con.close()
    conn = create_connection(name=f"Shop {uuid.uuid4().hex[:6]}", type="sqlite",
                             config={"database": str(db_path)}, user_token=token, org_id=org_id)
    h = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    on = test_client.put("/api/organization/settings",
                         json={"config": {"enable_custom_queries": {"value": True}}}, headers=h)
    assert on.status_code == 200, on.text
    return {"h": h, "db_path": db_path, "base": f"/api/connections/{conn['id']}/custom-queries"}


def _create(test_client, shop, **schedule):
    body = {"name": f"orders_{uuid.uuid4().hex[:6]}", "definition_sql": "SELECT * FROM orders", **schedule}
    return test_client.post(shop["base"], json=body, headers=shop["h"], params=WAIT)


@pytest.mark.e2e
def test_a_table_with_no_schedule_loads_once_and_has_no_next_refresh(test_client, shop):
    created = _create(test_client, shop, refresh_schedule_mode="none")
    assert created.status_code == 200, created.text
    table = created.json()
    assert table["refresh_schedule_mode"] == "none"
    assert table["no_rows"] == 5 and table["last_refresh_status"] == "ok"
    assert table["next_run_at"] is None

    con = sqlite3.connect(shop["db_path"])
    con.execute("INSERT INTO orders VALUES (6, 60)")
    con.commit()
    con.close()
    refreshed = test_client.post(f"{shop['base']}/{table['id']}/refresh", params=WAIT, headers=shop["h"])
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["no_rows"] == 6, "Refresh now still reloads it"


@pytest.mark.e2e
def test_a_cron_schedule_is_stored_and_can_be_switched_off_and_back(test_client, shop):
    created = _create(test_client, shop, refresh_schedule_mode="cron", refresh_cron="0 8 * * 1-5")
    assert created.status_code == 200, created.text
    table = created.json()
    assert (table["refresh_schedule_mode"], table["refresh_cron"]) == ("cron", "0 8 * * 1-5")
    url = f"{shop['base']}/{table['id']}"

    off = test_client.put(url, json={"refresh_schedule_mode": "none"}, headers=shop["h"], params=WAIT)
    assert off.status_code == 200, off.text
    assert off.json()["refresh_schedule_mode"] == "none" and off.json()["next_run_at"] is None

    back = test_client.put(url, json={"refresh_schedule_mode": "cron", "refresh_cron": "30 6 1 * *"},
                           headers=shop["h"], params=WAIT)
    assert back.status_code == 200, back.text
    assert back.json()["refresh_cron"] == "30 6 1 * *"


@pytest.mark.e2e
@pytest.mark.parametrize("schedule", [
    {"refresh_schedule_mode": "cron"},
    {"refresh_schedule_mode": "cron", "refresh_cron": "not a cron"},
    {"refresh_schedule_mode": "cron", "refresh_cron": "61 8 * * *"},
    {"refresh_schedule_mode": "cron", "refresh_cron": "0 8 31 2 *"},
    {"refresh_schedule_mode": "sometimes"},
])
def test_a_bad_schedule_is_refused_before_anything_is_created(test_client, shop, schedule):
    refused = _create(test_client, shop, **schedule)
    assert refused.status_code == 400, refused.text
    assert test_client.get(shop["base"], headers=shop["h"]).json() == []
