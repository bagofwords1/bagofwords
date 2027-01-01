"""Alembic helpers for the dashboard corpus.

`MAIN_BASE_REVISION` is the head of main when this branch was cut. The corpus
is written at that revision -- the schema customers have today -- and then
upgraded through this branch's migrations, so every corpus test also runs
our downgrade and upgrade. Until this branch adds a migration the base IS
the head and both steps are no-ops.
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from alembic import command
from tests.fixtures.dashboard_corpus.rows import sync_test_url

MAIN_BASE_REVISION = "grpllm01"

# The last schema-only revision of this branch: the corpus stops here unless
# a test asks for the data migration (phase 9), so the tests written for
# phases 1-8 keep the data as customers have it before the upgrade.
PRE_MIGRATION_REVISION = "dashfc07"

# The last revision of release 0.0.560 (commit 052d73926). Customers skip
# releases; the oldest-upgrade test starts here.
OLD_RELEASE_REVISION = "codeperm01"


def script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config("alembic.ini"))


def current_revisions(url: str) -> tuple[str, ...]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return tuple(MigrationContext.configure(conn).get_current_heads())
    finally:
        engine.dispose()


@contextmanager
def alembic_pointed_at(url: str) -> Iterator[Config]:
    """A Config whose migrations run against `url`.

    alembic/env.py resolves the URL from settings.TEST_DATABASE_URL under
    TESTING and ignores the config's own url, so point that setting (and the
    env var) at `url` for the duration and restore it afterwards -- the same
    dance as the conftest template build.
    """
    from app.settings.config import settings

    restore_unstamped_application_schema(url)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    saved_setting = settings.TEST_DATABASE_URL
    saved_env = os.environ.get("TEST_DATABASE_URL")
    settings.TEST_DATABASE_URL = url
    os.environ["TEST_DATABASE_URL"] = url
    try:
        yield cfg
    finally:
        settings.TEST_DATABASE_URL = saved_setting
        if saved_env is not None:
            os.environ["TEST_DATABASE_URL"] = saved_env
        else:
            os.environ.pop("TEST_DATABASE_URL", None)


@contextmanager
def scratch_database(tmp_path) -> Iterator[str]:
    """An empty database next to the test database, on the same backend:
    a SQLite file, or a fresh database on the test Postgres server."""
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    test_url = sync_test_url()
    if test_url.startswith("sqlite"):
        yield f"sqlite:///{tmp_path}/scratch.db"
        return
    url = make_url(test_url)
    name = f"{url.database}_scratch"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        yield url.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def downgrade_test_db_to_base() -> None:
    """Take the test database back to main's schema (no-op while base == head)."""
    url = sync_test_url()
    if current_revisions(url) == (MAIN_BASE_REVISION,):
        return
    remove_schema_only_revisions(url)
    with alembic_pointed_at(url) as cfg:
        command.downgrade(cfg, MAIN_BASE_REVISION)
    assert current_revisions(url) == (MAIN_BASE_REVISION,)


# Schema-only revisions that come after the data migration (dashfc08). The
# code at head reads their tables and columns, so a corpus stopped before the
# data migration gets them too: their upgrade() runs on its own, unstamped,
# and is idempotent, so a later `upgrade head` finds it done.
SCHEMA_ONLY_AFTER_DATA_MIGRATION = ("collab01", "refhist01", "connfail01", "hostapp01", "activity01", "embedmrg01", "credit01", "origin01", "payload01", "connapps01", "pubkeep01", "auditcontract01", "conndownalert01", "connalertmode01", "connalertstate01", "dashlist01", "dashlist02", "schedagents01", "roleovr01", "ctxcomp02", "dskind01", "cqruns01", "shwinfo01", "artpopup01", "dashacc01", "folder01", "folder02", "folder03", "folder04", "folder05", "folder06", "folder07", "folder08", "folder10", "folder11", "folder12", "decmodel01", "dashdesc01", "queryexec01", "queryexec02", "queryexec03", "ctxclear01", "toolconfte01", "slackchan01", "steerat01", "notifres01", "exposed01", "formernames01", "permmode01", "permmode02", "connsince01", "connchat01", "appuser01", "fabrls01", "fabhold01", "liveaccess01", "clscol01", "protected_entity01", "idxunits01", "dashfold01", "sharedtask01", "folderpub01", "llmxsec01", "idxtrigger01", "runjob01", "prerun01", "bcast01", "prerunparams01", "prerundays01", "gitverifyssl01", "refretry01", "cqjobs01", "queryrun01", "idjag01", "fileindex01", "fileindex02", "ratelimit01", "idxalert01", "appuserapi01", "bgtools01", "entformer01", "connact01", "cqsched01", "bcastwa01", "stepoutcome01", "prehook01", "harness01", "wainb01", "runjob02", "convdata01", "bcastmail01", "shareorg01", "harnessdec01", "harnessdec02", "appharn01", "harnessdec03", "embedappr01", "tconfdisp01", "privcontent01", "lora01", "lora02", "lora03", "trainingscope01", "trainretain01", "stepfiles01", "filereplace01", "secrets01", "watches01", "watches02", "watches03", "stepstmts01", "judge0002", "tracefocus01", "instrver01", "instrkind01")


# Later revisions that add columns to the tables connapps01 creates. A test
# that round-trips connapps01 on its own, on a head database, gets those tables
# back at connapps01's shape; it replays these afterwards (their upgrade() is
# idempotent) so head code finds the columns it reads.
AFTER_CONNECTED_APPLICATIONS = ("folder10", "appuser01", "idjag01")


def replay_after_connected_applications() -> None:
    """Call inside an ``Operations.context`` that just ran connapps01's upgrade()."""
    script = script_directory()
    for revision in AFTER_CONNECTED_APPLICATIONS:
        script.get_revision(revision).module.upgrade()


def restore_unstamped_application_schema(url: str) -> None:
    """Undo only the corpus's unstamped table move before replaying history.

    The released hostapp01 checks for host_applications before creating its
    child tables. connapps01 moves that parent, so replaying hostapp01 over an
    unstamped connapps01 would try to create those children twice. Keep the
    released migration immutable; restore its parent in the test harness.
    Normally stamped databases never take this path.
    """
    from alembic.operations import Operations

    script = script_directory()
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            if not inspect(conn).has_table("connected_applications"):
                return
            context = MigrationContext.configure(conn)
            applied = {revision.revision for revision in
                       script.iterate_revisions(context.get_current_heads(), "base")}
            if "connapps01" in applied:
                return
            with Operations.context(context):
                script.get_revision("connapps01").module.downgrade()
    finally:
        engine.dispose()


def apply_schema_only_revisions(url: str) -> None:
    from alembic.operations import Operations

    restore_unstamped_application_schema(url)
    script = script_directory()
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                for revision in SCHEMA_ONLY_AFTER_DATA_MIGRATION:
                    script.get_revision(revision).module.upgrade()
    finally:
        engine.dispose()


DATA_MIGRATION_REVISION = "dashfc08"


def _stamped_past_data_migration(script: ScriptDirectory, heads: tuple[str, ...]) -> bool:
    """True when the data migration is in the stamped history of `heads`.

    Then every schema-only revision above it is stamped too (or not applied
    at all), and `alembic downgrade` undoes them itself -- running their
    downgrade() by hand first would undo them twice. Read from the revision
    graph, so a migration added on top of the head needs no list update here.
    """
    if not heads:
        return False
    applied = {rev.revision for rev in script.iterate_revisions(heads, "base")}
    return DATA_MIGRATION_REVISION in applied


def remove_schema_only_revisions(url: str) -> None:
    """Undo apply_schema_only_revisions before a downgrade below the data
    migration (their downgrade is idempotent too)."""
    from alembic.operations import Operations

    script = script_directory()
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            context = MigrationContext.configure(conn)
            if _stamped_past_data_migration(script, context.get_current_heads()):
                return  # stamped: alembic's own downgrade undoes them
            with Operations.context(context):
                for revision in reversed(SCHEMA_ONLY_AFTER_DATA_MIGRATION):
                    script.get_revision(revision).module.downgrade()
    finally:
        engine.dispose()


def upgrade_test_db_to_head(target: str = "head") -> None:
    url = sync_test_url()
    with alembic_pointed_at(url) as cfg:
        command.upgrade(cfg, target)
    if target != "head" and target not in SCHEMA_ONLY_AFTER_DATA_MIGRATION:
        apply_schema_only_revisions(url)
