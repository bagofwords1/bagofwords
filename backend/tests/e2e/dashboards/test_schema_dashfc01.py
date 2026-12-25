"""Phase 1: the dashboards schema exists exactly as specified, and nothing reads it yet.

The expected shape below is the approved phase-1 plan, column by column. It is
checked against the migrated database on SQLite and on Postgres, so a
migration that drifts from the plan -- or from the ORM models -- fails here.
"""

import pytest
from sqlalchemy import Boolean, DateTime, String, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.types import JSON

from tests.fixtures.dashboard_corpus.alembic_at import (
    MAIN_BASE_REVISION,
    alembic_pointed_at,
    current_revisions,
    scratch_database,
    script_directory,
)
from tests.fixtures.dashboard_corpus.rows import Rows, sync_test_url

# (type, length, nullable, server_default) -- server_default None means "none set";
# booleans are compared as True/False whatever the dialect renders.
S36 = (String, 36)
NEW_ARTIFACT_COLUMNS = {
    "owner_id": (S36, True, None),
    "project_id": (S36, True, None),
    "visibility": ((String, 20), False, "none"),
    "slug": ((String, 255), True, None),
    "shared_run_identity": ((String, 20), False, "viewer"),
    "include_data_tab": ((Boolean, None), False, True),
    "chat_enabled": ((Boolean, None), False, False),
    "chat_data_source_ids": ((JSON, None), True, None),
    "chat_model_id": (S36, True, None),
    "cron_schedule": ((String, None), True, None),
    "refresh_on_view": ((Boolean, None), False, True),
    "last_run_at": ((DateTime, None), True, None),
    "notification_subscribers": ((JSON, None), True, None),
    "published_release_id": (S36, True, None),
}
NEWLY_NULLABLE = [("artifacts", "report_id"), ("visualizations", "report_id"), ("step_user_results", "report_id"),
                  ("queries", "widget_id")]  # the last one by dashfc02
NEW_TABLES = ["artifact_releases", "artifact_release_data_source_association",
              "artifact_release_file_association", "artifact_shares"]


@pytest.fixture
def insp():
    engine = create_engine(sync_test_url())
    try:
        yield inspect(engine)
    finally:
        engine.dispose()


@pytest.mark.e2e
def test_models_declare_what_the_database_has(insp):
    """For every table this phase touches, the ORM columns and nullability
    match the migrated database (no other test compares the two)."""
    import app.models.artifact  # noqa: F401
    import app.models.artifact_release  # noqa: F401
    from app.models.base import Base

    changed = {(t, c) for t, c in NEWLY_NULLABLE}
    changed |= {("artifacts", c) for c in NEW_ARTIFACT_COLUMNS}
    changed |= {("queries", "artifact_release_id"), ("visualizations", "artifact_release_id"),
                ("reports", "source_artifact_id")}
    problems = []
    for table in ["artifacts", "queries", "visualizations", "step_user_results", "reports", *NEW_TABLES]:
        model = Base.metadata.tables.get(table)
        if model is None:
            problems.append(f"no model for {table}")
            continue
        db = {c["name"]: c["nullable"] for c in insp.get_columns(table)}
        problems += [f"{table}.{c.name} is in the model, not in the database"
                     for c in model.columns if c.name not in db]
        problems += [f"{table}.{col} is in the database, not in the model"
                     for t, col in sorted(changed) if t == table and col not in model.columns]
        if table in NEW_TABLES:
            problems += [f"{table}.{name} is in the database, not in the model"
                         for name in db if name not in model.columns]
        checked = [c for c in model.columns if c.name in db and not c.primary_key
                   and (table in NEW_TABLES or (table, c.name) in changed)]
        problems += [f"{table}.{c.name}: model nullable={c.nullable}, database {db[c.name]}"
                     for c in checked if c.nullable != db[c.name]]
    model_slug = {(i.name, i.unique) for i in Base.metadata.tables["artifacts"].indexes}
    if ("uq_artifacts_slug", True) not in model_slug:
        problems.append("artifacts model does not declare unique uq_artifacts_slug")
    for table in NEW_TABLES:
        db_pk = insp.get_pk_constraint(table).get("name")
        model_pk = Base.metadata.tables[table].primary_key.name
        if db_pk and model_pk != db_pk:
            problems.append(f"{table}: model primary key named {model_pk!r}, database {db_pk!r}")
    assert not problems, "\n".join(problems)


@pytest.mark.e2e
def test_check_constraints_are_enforced(corpus, corpus_rows):
    rows, ids = corpus_rows, corpus.ids
    release = rows.insert("artifact_releases", artifact_id=ids["conv_one_dash/dash"],
                          organization_id=corpus.cast.org_id, content={})
    with pytest.raises(IntegrityError):  # a query owned by a conversation and a release at once
        rows.update("queries", ids["conv_one_dash/q_sales"], artifact_release_id=release)
    with pytest.raises(IntegrityError):
        rows.update("visualizations", ids["conv_one_dash/q_sales/viz"], artifact_release_id=release)
    with pytest.raises(IntegrityError):  # a share with no principal
        rows.insert("artifact_shares", artifact_id=ids["conv_one_dash/dash"])
    with pytest.raises(IntegrityError):  # and with both
        rows.insert("artifact_shares", artifact_id=ids["conv_one_dash/dash"],
                    user_id=corpus.cast.id("member"), group_id=corpus.cast.groups["analysts"])
    # The allowed shapes still go in.
    rows.update("queries", ids["conv_no_dash/q_sales"], report_id=None, artifact_release_id=release)
    rows.insert("artifact_shares", artifact_id=ids["conv_one_dash/dash"], user_id=corpus.cast.id("member"))


@pytest.mark.e2e
def test_concurrent_upgrades_take_turns(tmp_path):
    """Every pod runs `alembic upgrade head` on boot (start.sh). Two pods at
    once on Postgres must both finish, with the chain applied once. Separate
    processes, as pods are (alembic's context is not thread-safe)."""
    if not sync_test_url().startswith("postgresql"):
        pytest.skip("the migration lock is a Postgres advisory lock")
    import os
    import subprocess
    import sys
    from pathlib import Path

    from alembic import command

    backend = Path(__file__).resolve().parents[3]
    with scratch_database(tmp_path) as url:
        with alembic_pointed_at(url) as cfg:
            command.upgrade(cfg, MAIN_BASE_REVISION)
        env = {**os.environ, "TESTING": "true", "TEST_DATABASE_URL": url}
        pods = [subprocess.Popen([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=backend, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                for _ in range(2)]
        outputs = [p.communicate(timeout=600)[0] for p in pods]
        failed = [out[-2000:] for p, out in zip(pods, outputs, strict=True) if p.returncode != 0]
        assert not failed, "\n---\n".join(failed)
        assert current_revisions(url) == (script_directory().get_current_head(),)
        rows = Rows(create_engine(url))
        try:
            with rows.engine.connect() as conn:
                assert conn.execute(text("SELECT count(*) FROM alembic_version")).scalar() == 1
        finally:
            rows.close()
