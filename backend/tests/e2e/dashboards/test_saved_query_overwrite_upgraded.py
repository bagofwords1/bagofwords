"""Save Query -> "Update existing" on a database that was upgraded.

`migrated_corpus` is the corpus as a customer's database after an upgrade:
its rows were written at an old schema and carried through every revision.
A saved query that predates the feature must be offered and overwritten like
one saved today (the contract itself is in rbac/test_saved_query_overwrite).
"""
import pytest

from tests.e2e.dashboards.dashboard_setup import as_

pytestmark = pytest.mark.e2e


def test_a_saved_query_from_an_upgraded_database_can_be_overwritten(migrated_corpus, test_client):
    corpus = migrated_corpus
    entity_id = corpus.ids["entity_from_step"]
    saved_from = corpus.ids["conv_one_dash/q_sales/step"]
    later = corpus.ids["conv_one_dash/q_customers/step"]
    admin = as_(corpus, "admin")

    before = test_client.get(f"/api/entities/{entity_id}", headers=admin)
    assert before.status_code == 200, before.text
    before = before.json()
    assert before["source_step_id"] == saved_from

    targets = test_client.get(f"/api/entities/from_step/{later}/overwrite_targets", headers=admin)
    assert targets.status_code == 200, targets.text
    assert entity_id in {t["id"] for t in targets.json()["targets"]}
    # The result it was saved from does not offer to overwrite its own query.
    own = test_client.get(f"/api/entities/from_step/{saved_from}/overwrite_targets", headers=admin)
    assert own.status_code == 200, own.text
    assert entity_id not in {t["id"] for t in own.json()["targets"]}

    response = test_client.put(f"/api/entities/{entity_id}/from_step/{later}", json={}, headers=admin)
    assert response.status_code == 200, response.text
    after = test_client.get(f"/api/entities/{entity_id}", headers=admin).json()
    assert after["source_step_id"] == later
    for kept in ("id", "slug", "title", "owner_id", "status", "global_status", "private_status"):
        assert after[kept] == before[kept], kept

    # Saving as new, as every client written before this does, still works.
    created = test_client.post(f"/api/entities/from_step/{saved_from}", json={"title": "copy"}, headers=admin)
    assert created.status_code == 200, created.text
    assert created.json()["id"] != entity_id
