import asyncio
import pytest
import os
import sys
import atexit
import shutil
import time
import uuid
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Generator, AsyncGenerator
from fastapi.testclient import TestClient
from alembic.config import Config
from alembic import command

# ============================================================================
# PostgreSQL Container Support - MUST run before app imports
# ============================================================================
_postgres_container = None


def _get_db_backend_from_argv():
    """Resolve the DB backend at conftest module-load time (before pytest has
    parsed options).

    Under pytest-xdist the worker subprocesses do NOT receive the original
    ``--db`` on ``sys.argv`` — only the controller does. So we check the
    ``TEST_DB`` env var FIRST: the controller exports it in ``pytest_configure``
    (see below) before xdist spawns workers, and workers inherit it. Without
    this, a worker would fall back to sqlite even for ``--db=postgres`` and then
    try to run the Postgres schema reset against a sqlite URL.
    """
    env_backend = os.environ.get("TEST_DB")
    if env_backend:
        return env_backend
    for i, arg in enumerate(sys.argv):
        if arg == "--db" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--db="):
            return arg.split("=", 1)[1]
    return "sqlite"


def _setup_test_database():
    """Setup test database - called at module load time, before app imports."""
    global _postgres_container
    
    db_backend = _get_db_backend_from_argv()
    print(f"\n📊 Test database backend: {db_backend}")

    if db_backend == "external":
        # Use a pre-existing Postgres pointed to by TEST_DATABASE_URL.
        # Skips the testcontainers spin-up (requires Docker), useful when
        # validating against a sandbox PG already running on the host.
        external_url = os.environ.get("TEST_DATABASE_URL")
        if not external_url:
            raise RuntimeError("--db=external requires TEST_DATABASE_URL to be set")
        print(f"🔗 Using external test database: {external_url.split('@')[1] if '@' in external_url else external_url}")
    elif db_backend == "postgres":
        # One server per run, one database per process. The xdist controller
        # (or whoever runs first) starts the container and exports its URL;
        # every worker inherits that env and only derives its own database
        # name from it. Previously the controller AND each worker each
        # started a container of their own (three at -n 2), which was both
        # slow to boot and the bulk of the job's memory. A pre-set
        # TEST_DATABASE_URL (a CI service container, a local docker run) is
        # honoured the same way, so a Docker socket is not required.
        preset_url = os.environ.get("TEST_DATABASE_URL")
        if preset_url:
            base_url = preset_url
            print(f"🔗 Reusing PostgreSQL server: {base_url.split('@')[1] if '@' in base_url else base_url}")
        else:
            from testcontainers.postgres import PostgresContainer

            print("🐘 Starting PostgreSQL container...")
            # A throwaway test server needs no crash safety. Without fsync,
            # every commit and the checkpoint each CREATE/DROP DATABASE forces
            # stop waiting on the disk; query behavior is unchanged.
            #
            # Trust auth: every TestClient request runs on its own event loop
            # and so opens a new connection, and a SCRAM handshake (computed in
            # Python by asyncpg) cost ~15ms of each, about a quarter of the
            # rbac suite's time. Trust is safe only because the port is
            # published on 127.0.0.1 alone. Password auth against a real
            # server stays covered by tests/e2e/test_app_database_password_auth.py.
            _postgres_container = (
                PostgresContainer("postgres:15")
                .with_command("postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off")
                .with_env("POSTGRES_HOST_AUTH_METHOD", "trust")
                .with_bind_ports(5432, ("127.0.0.1", None))
            )
            _postgres_container.start()

            # testcontainers returns a postgresql+psycopg2:// URL
            base_url = _postgres_container.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
            print(f"✅ PostgreSQL container ready: {base_url.split('@')[1] if '@' in base_url else base_url}")
            atexit.register(_cleanup_container)

        # Set the env var BEFORE settings loads: the app engine reads it once.
        worker = os.environ.get("PYTEST_XDIST_WORKER")
        if worker:
            url = make_url(base_url)
            base_url = url.set(database=f"{url.database}_{worker}").render_as_string(hide_password=False)
        os.environ["TEST_DATABASE_URL"] = base_url
    else:
        # SQLite - set URL with process ID and UUID for isolation (prevents CI race conditions)
        os.environ["TEST_DATABASE_URL"] = f"sqlite:///db/test_{os.getpid()}_{uuid.uuid4().hex[:8]}.db"


def _cleanup_container():
    """Cleanup PostgreSQL container."""
    global _postgres_container
    if _postgres_container is not None:
        print("\n🛑 Stopping PostgreSQL container...")
        _postgres_container.stop()
        _postgres_container = None


def _use_cheap_password_hashing():
    """Make argon2 cheap in tests (must run before app modules import it).

    Production defaults (time_cost=3, 64 MiB) cost ~0.15s per hash+verify,
    and nearly every e2e test signs up and logs in several users. The
    parameters are encoded in each hash, so hashing and verifying stay
    consistent; only the work factor changes.
    """
    from pwdlib.hashers import argon2 as pw_argon2

    orig_init = pw_argon2.Argon2Hasher.__init__

    def fast_init(self, time_cost=1, memory_cost=1024, parallelism=1, **kwargs):
        orig_init(self, time_cost=time_cost, memory_cost=memory_cost, parallelism=parallelism, **kwargs)

    pw_argon2.Argon2Hasher.__init__ = fast_init


_use_cheap_password_hashing()

# >>> CRITICAL: Setup database BEFORE importing app modules <<<
_setup_test_database()

# Now it's safe to import app modules (env var is set)
from app.models.base import Base
from app.settings.config import settings
from app.settings.database import create_async_database_engine, create_async_session_factory

# Ensure the application uses the test database/engine during tests
settings.TESTING = True

# The suite's client runs each request on its own event loop, which would
# cancel a non-streaming run's post-answer tail along with the request. Tests
# of that early return opt back in with a long-lived client.
from app.services.completion_service import CompletionService as _CompletionService
_CompletionService.RETURN_ON_ANSWER_ENABLED = False

# Likewise an eval run executes in the background of the request that created
# it. Here it executes when a test streams it, unless the test opts back in.
from app.services.test_run_service import TestRunService as _TestRunService
_TestRunService.EXECUTE_ON_START_ENABLED = False


def pytest_addoption(parser):
    """Add --db CLI option for selecting test database backend."""
    parser.addoption(
        "--db",
        action="store",
        default="sqlite",
        choices=["sqlite", "postgres", "external"],
        help="Database backend for tests: sqlite (default, fast), postgres (testcontainers, thorough), or external (use pre-set TEST_DATABASE_URL — for sandboxes without Docker)"
    )
    parser.addoption(
        "--sample-params",
        action="store_true",
        default=False,
        help="Run a sample of each large parametrize matrix instead of every case (see tests/param_sample.py). CI passes it on pull requests."
    )


def pytest_sessionstart(session):
    """Move everything loaded so far (the app and its heavy dependencies)
    into the permanent GC generation, so automatic full collections during
    the run stop rescanning it."""
    import gc
    gc.collect()
    gc.freeze()


def pytest_configure(config):
    """Configure pytest markers."""
    # Export the selected backend so pytest-xdist workers pick it up at
    # module-load (their sys.argv lacks --db). This runs in the controller
    # before workers are spawned, and again harmlessly in each worker; either
    # way _get_db_backend_from_argv() then resolves the same backend everywhere,
    # so every worker starts its own Postgres container / sqlite file.
    os.environ["TEST_DB"] = config.getoption("--db", default="sqlite")
    # ``pytester``: runs pytest in-process, so a test can check this
    # conftest's hooks against a real run (tests/unit/test_test_client_loop.py).
    # Registered here rather than with ``pytest_plugins``, which pytest
    # rejects in a conftest below the rootdir (a run started from the repo
    # root); a no-op if it is already loaded or blocked (-p no:pytester).
    config.pluginmanager.import_plugin("pytester")
    config.addinivalue_line("markers", "e2e: marks tests as end-to-end tests")
    config.addinivalue_line(
        "markers",
        "evals: agent eval tests — real LLM + fixture data source; opt-in via "
        "-m evals and require OPENAI_API_KEY_TEST (or equivalent) to be set.",
    )
    config.addinivalue_line(
        "markers",
        "integration: needs a live external dependency — a Docker daemon for a "
        "source-database container, or credentials in integrations.json. Skips "
        "itself when the dependency is absent, so it is safe to leave in a "
        "default run.",
    )
    config.addinivalue_line(
        "markers",
        "default_skills: let a new organization receive the pre-built skills "
        "flagged default_enabled, as it does in production. Off everywhere "
        "else — see no_default_skills.",
    )
    config.addinivalue_line(
        "markers",
        "per_request_loop: give each test_client request of this test an "
        "event loop of its own instead of the test's shared loop. Required "
        "for a test that issues test_client requests from more than one "
        "thread (see tests/fixtures/client.py).",
    )
    from tests.fixtures.client import per_request_loop_enabled

    try:
        per_request_loop_enabled()  # a mistyped kill switch stops the run here
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from None


# The process's counts of test-failing loop problems when a test's setup began.
_LOOP_PROBLEMS_AT_SETUP = pytest.StashKey[dict]()


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """Before the test's fixtures: choose its ``test_client`` loop mode, watch
    its thread for requests from other threads, and note the test-failing loop
    problems so far (see pytest_runtest_teardown)."""
    import threading

    from tests.fixtures.client import (
        failing_problems,
        use_per_request_loop,
        watch_test_thread,
    )

    use_per_request_loop(item.get_closest_marker("per_request_loop") is not None)
    watch_test_thread(threading.get_ident())
    item.stash[_LOOP_PROBLEMS_AT_SETUP] = failing_problems()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """End the test's ``test_client`` event loop at the test boundary.

    Requests of one test share a loop (see tests/fixtures/client.py). Before
    the test's fixture finalizers run, an idle loop is stopped (its pooled
    connections released on the loop first), so work a request left in
    executor threads is joined while the test's mocks are still in place, as
    when every request had its own loop. A loop with a request still in flight
    is left running then: a fixture may end its own threaded request in its
    teardown. After the finalizers the loop is stopped in any case, waiting
    for requests in flight (see ``_TestLoop.stop``), which also covers
    fixture teardowns that made requests. No loop, task, executor thread or
    connection outlives the test. Cheap when no request was made.

    A failure of the first stop is raised only after the finalizers ran, so
    ``monkeypatch`` and the rest are always undone; if a finalizer or the
    second stop fails too, that error is raised with the first stop's failure
    attached as a note.

    The test fails, in its teardown, if any of these happened during it (in
    its body, its fixtures or a stop): a stop gave up waiting for a request
    in flight (``boundary_wait_timeouts``), the loop's own cleanup failed
    (``cleanup_errors``), a task raised while being cancelled
    (``cancel_errors``, logged with its traceback), or a request came from
    another thread while one was in flight in a test not marked
    ``per_request_loop`` (``cross_thread_requests``).
    """
    import traceback

    from tests.fixtures.client import (
        failing_problems,
        stop_test_loop,
        use_per_request_loop,
        watch_test_thread,
    )

    def keep_first_stop_failure(exc):
        if pre_error is not None:
            exc.add_note(
                "The test_client loop's first stop (before the finalizers) "
                "also failed:\n" + "".join(traceback.format_exception(pre_error))
            )

    pre_error = None
    try:
        stop_test_loop(if_idle=True)
    except BaseException as exc:
        pre_error = exc
    try:
        result = yield
    except BaseException as exc:
        keep_first_stop_failure(exc)
        raise
    finally:
        try:
            stop_test_loop()
        except BaseException as exc:
            keep_first_stop_failure(exc)
            raise
        finally:
            use_per_request_loop(False)
            watch_test_thread(None)
    if pre_error is not None:
        raise pre_error
    before = item.stash.get(_LOOP_PROBLEMS_AT_SETUP, {})
    happened = {
        name: n - before.get(name, 0)
        for name, n in failing_problems().items()
        if n - before.get(name, 0)
    }
    if happened:
        pytest.fail(
            "test_client loop problems in this test: "
            + " ".join(f"{name}={n}" for name, n in happened.items())
            + " (the warnings on stderr and in the log say what happened; "
            "boundary_wait_timeouts: a request was still running in another "
            "thread when its loop had to stop; cross_thread_requests: mark "
            "the test @pytest.mark.per_request_loop; see "
            "tests/fixtures/client.py)",
            pytrace=False,
        )
    return result


# Loop health per worker, reported in the terminal summary: worker name ->
# its non-zero problem counters, or None when it sent no report.
_LOOP_HEALTH = {}
_LOOP_HEALTH_KEY = "bow_test_client_loop_problems"


def pytest_sessionfinish(session, exitstatus):
    """Stop the last ``test_client`` loop and report this process's loop
    problems: an xdist worker sends them to the controller; a run without
    workers keeps them for its own summary. The xdist controller runs no
    tests and reports nothing of its own."""
    from tests.fixtures.client import loop_problems, stop_test_loop

    stop_test_loop()
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput[_LOOP_HEALTH_KEY] = loop_problems()
    elif not session.config.pluginmanager.has_plugin("dsession"):
        _LOOP_HEALTH["main"] = loop_problems()


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_setupnodes(config, specs):
    """xdist controller: every worker it starts is expected to report; one
    that never does is shown as "no report"."""
    for spec in specs:
        _LOOP_HEALTH.setdefault(spec.id, None)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """xdist controller: collect a finished worker's loop problems."""
    _LOOP_HEALTH[node.gateway.id] = getattr(node, "workeroutput", {}).get(_LOOP_HEALTH_KEY)


def pytest_terminal_summary(terminalreporter):
    """One line per worker with the loop mode and its non-zero test_client
    loop problem counters, printed on every run so CI logs show the loop's
    health."""
    from tests.fixtures.client import loop_health_lines, loop_mode

    for line in loop_health_lines(_LOOP_HEALTH, loop_mode()):
        terminalreporter.write_line(line)


@pytest.fixture(scope="session", autouse=True)
def disable_telemetry_for_tests():
    """Disable telemetry during the entire pytest session via BowConfig only."""
    settings.bow_config.telemetry.enabled = False


@pytest.fixture(scope="function", autouse=True)
def _restore_default_event_loop_policy():
    """Undo the uvloop policy a test's real uvicorn server installs.

    uvicorn's default loop setup makes uvloop the event loop of the whole
    process, so every later TestClient request gets a uvloop loop, and that
    native memory is not given back: one golden-file test of the dashboards
    suite grew a worker by 544 MB under uvloop and 19 MB without it.
    """
    yield
    asyncio.set_event_loop_policy(None)


@pytest.fixture(scope="function", autouse=True)
def no_default_skills(request, monkeypatch):
    """Start every organization empty unless the test asks for the defaults.

    In production a new organization is created with the catalog's
    default_enabled skills already installed (seven published, global
    ``kind='skill'`` rows). Most of this suite was written against an empty
    organization and counts what it created — a list total, a badge, a
    changelog's removal count — so seeding those rows into every test would
    make each one carry the catalog's size. The seed is therefore off by
    default and switched on per test with ``@pytest.mark.default_skills``,
    which the skill-catalog tests use to cover the real creation path.
    """
    if request.node.get_closest_marker("default_skills"):
        yield
        return
    import app.services.skill_catalog_service as skill_catalog_service

    monkeypatch.setattr(skill_catalog_service, "list_default_skills", lambda: [])
    yield

from tests.fixtures.client import test_client
from tests.fixtures.object_storage import object_store
from tests.fixtures.litellm_proxy import litellm_proxy
from tests.fixtures.user import create_user
from tests.fixtures.auth import login_user, whoami
from tests.fixtures.organization import create_organization, add_organization_member, get_organization_members, update_organization_member, remove_organization_member, get_user_organizations, backdate_organization
from tests.fixtures.llm import create_llm_provider_and_models, get_models, get_default_model, set_llm_provider_as_default, toggle_llm_active_status, delete_llm_provider, create_openai_provider_with_base_url, update_llm_provider_base_url, create_azure_provider_and_models, create_bedrock_provider_and_models, create_vertex_provider_and_models, create_anthropic_provider_and_models
from tests.fixtures.report import create_report, get_reports, get_report, update_report, delete_report, publish_report, rerun_report, schedule_report, get_public_report, fork_report, set_visibility, get_shares, list_reports, star_report, unstar_report
from tests.fixtures.project import create_project, list_projects, get_project, update_project, delete_project, upsert_project_member, remove_project_member, move_report_to_project
from tests.fixtures.completion import create_completion, get_completions, create_completion_stream
from tests.fixtures.data_source import (
    create_data_source,
    get_data_sources,
    get_data_source,
    test_connection,
    update_data_source,
    delete_data_source,
    get_schema,
    refresh_schema,
    get_metadata_resources,
    update_metadata_resources,
    bulk_update_tables,
    update_tables_status_delta,
    get_full_schema_paginated,
    list_demo_data_sources,
    install_demo_data_source,
    create_domain_from_connection,
    create_domain_from_connections,
    dynamic_sqlite_db,
    empty_sqlite_db,
)
from tests.fixtures.connection import (
    create_connection,
    get_connections,
    get_connection,
    update_connection,
    delete_connection,
    test_connection_connectivity,
    refresh_connection_schema,
    get_connection_tables,
    wait_for_connection_indexing,
)
from tests.fixtures.connection_tool import (
    create_mcp_connection,
    create_custom_api_connection,
    refresh_connection_tools,
    get_connection_tools,
    update_connection_tool,
    batch_update_connection_tools,
)
from tests.fixtures.git_repository import (
    create_git_repository,
    get_git_repository,
    test_git_repository_connection,
    update_git_repository,
    delete_git_repository,
    index_git_repository,
    get_linked_instructions_count,
    sync_git_branch,
    push_build_to_git,
    get_git_repo_status,
    publish_build,
)
from tests.fixtures.instruction import create_instruction, create_global_instruction, get_instructions, get_instruction, update_instruction, delete_instruction, get_instructions_for_data_source, get_instruction_categories, get_instruction_statuses, create_label, list_labels, update_label, delete_label, get_instructions_by_source_type, unlink_instruction_from_git, bulk_update_instructions, bulk_delete_instructions
from tests.fixtures.entity import get_entities, get_entity, create_global_entity
from tests.fixtures.console_metrics import get_console_metrics, get_console_metrics_comparison, get_timeseries_metrics, get_table_usage_metrics, get_top_users_metrics, get_recent_negative_feedback, get_diagnosis_dashboard_metrics, get_agent_execution_summaries, create_test_data_for_console, get_tool_usage_metrics, get_llm_usage_metrics, seed_agent_executions, rollup_agent_executions
from tests.fixtures.mention import get_available_mentions
from tests.fixtures.eval import create_test_suite, get_test_suites, create_test_case, get_test_cases, get_test_case, get_test_suite, create_test_run, get_test_runs, get_test_run, get_suites_summary, import_suite_yaml, export_suite_yaml, seed_test_result
from tests.fixtures.file import upload_file, upload_csv_file, upload_excel_file, get_files, get_files_by_report, remove_file_from_report
from tests.fixtures.organization_settings import get_organization_settings, update_organization_settings, upload_organization_icon, delete_organization_icon, get_organization_icon
from tests.fixtures.api_key import create_api_key, list_api_keys, delete_api_key, api_key_request
from tests.fixtures.mcp import enable_mcp, disable_mcp
from tests.fixtures.oauth_server import create_oauth_client, list_oauth_clients, rotate_oauth_secret
from tests.fixtures.scheduled_prompt import create_scheduled_prompt, list_scheduled_prompts, update_scheduled_prompt, delete_scheduled_prompt
from tests.fixtures.build import (
    get_builds,
    get_build,
    get_main_build,
    get_build_contents,
    get_build_diff,
    get_build_diff_detailed,
    rollback_build,
)

from main import app


# ============================================================================
# Git Write Credentials
# ============================================================================

@pytest.fixture
def git_write_credentials():
    """Returns git write credentials or None if not configured.
    
    Set environment variables:
    - TEST_GIT_PAT: Personal Access Token for push/PR tests
    - TEST_GIT_SSH_KEY: SSH key for push tests (alternative to PAT)
    - TEST_GIT_WRITE_REPO_URL: Writable test repository URL
    """
    pat = os.environ.get("TEST_GIT_PAT")
    ssh_key = os.environ.get("TEST_GIT_SSH_KEY")
    repo_url = os.environ.get("TEST_GIT_WRITE_REPO_URL")
    
    if pat or ssh_key:
        return {
            "pat": pat,
            "ssh_key": ssh_key,
            "repo_url": repo_url,
        }
    return None


@pytest.fixture
def skip_without_git_write(git_write_credentials):
    """Skip test if git write credentials not configured."""
    if not git_write_credentials:
        pytest.skip(
            "Git write credentials not configured. "
            "Set TEST_GIT_PAT or TEST_GIT_SSH_KEY env vars to enable."
        )
    return git_write_credentials


@pytest.fixture(scope="session")
def db_backend(request):
    """Get the database backend from CLI option."""
    return request.config.getoption("--db", default="sqlite")


@pytest.fixture(scope="session")
def alembic_config(db_backend):
    """Create Alembic configuration object."""
    test_url = os.environ.get("TEST_DATABASE_URL", settings.TEST_DATABASE_URL)
    print(f"Using test database URL: {test_url} (backend: {db_backend})")
    
    # Ensure required directories exist for tests
    backend_dir = os.path.dirname(os.path.dirname(__file__))
    
    for dir_name in ["uploads/files", "uploads/branding"]:
        dir_path = os.path.join(backend_dir, dir_name)
        if not os.path.exists(dir_path):
            print(f"Creating {dir_name} directory: {dir_path}")
            os.makedirs(dir_path, exist_ok=True)
    
    if db_backend == "sqlite":
        # Ensure the database directory exists for SQLite
        db_dir = os.path.join(backend_dir, "db")
        if not os.path.exists(db_dir):
            print(f"Creating database directory: {db_dir}")
            os.makedirs(db_dir, exist_ok=True)
        
        # Convert async driver to sync for alembic
        sync_url = test_url.replace('sqlite+aiosqlite:', 'sqlite:')
    else:
        # PostgreSQL - ensure we use sync driver for alembic
        sync_url = test_url.replace('postgresql+asyncpg://', 'postgresql://')
    
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", sync_url)
    return alembic_cfg


def _reset_postgres_schema(alembic_config):
    """Drop and recreate public schema to clean up ENUMs, types, etc.

    Terminates any other backends on this database first — without this,
    a leaked `idle in transaction` session from a prior test holds locks
    and the DROP SCHEMA blocks indefinitely (was the source of 6h CI hangs).
    """
    from sqlalchemy import create_engine, text
    engine = create_engine(alembic_config.get_main_option("sqlalchemy.url"))
    with engine.connect() as conn:
        conn.execute(text(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        ))
        conn.execute(text("SET statement_timeout = '60s'"))
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("GRANT ALL ON SCHEMA public TO public"))
        conn.commit()
    engine.dispose()


def _sqlite_db_file(alembic_config):
    """Filesystem path of the SQLite test DB from the alembic url."""
    return alembic_config.get_main_option("sqlalchemy.url").replace('sqlite:///', '')


def _remove_sqlite_files(db_file):
    """Remove a SQLite DB file and any WAL/SHM sidecars."""
    for path in (db_file, db_file + "-wal", db_file + "-shm"):
        if os.path.exists(path):
            os.remove(path)


def _build_sqlite_template(db_file):
    """Build the per-session SQLite template DB and return its path.

    The sqlite leg used to replay the entire alembic history (150+ revisions)
    on a file DB for *every* test via upgrade→head / downgrade→base. That
    per-test cost grew with each new migration until the suite stopped
    finishing inside the CI timeout and was cancelled mid-run.

    We can't just `create_all` from the ORM models: several revisions are data
    migrations (e.g. default RBAC roles/permissions, connection backfills) that
    a schema-only build would skip, breaking permission-dependent tests. So we
    run the real migration chain exactly once per session into a template file,
    then each test clones that file (a millisecond filesystem copy) for full
    fidelity with no per-test replay. The postgres leg still replays migrations
    per test, keeping the migration chain under CI coverage there.
    """
    template_file = db_file + ".template"
    _remove_sqlite_files(template_file)
    template_url = f"sqlite:///{template_file}"
    template_cfg = Config("alembic.ini")
    template_cfg.set_main_option("sqlalchemy.url", template_url)
    # alembic/env.py resolves the URL via get_db_url() -> settings.TEST_DATABASE_URL
    # under TESTING (it ignores the alembic config url), so point that at the
    # template for the duration of the build, then restore.
    saved_setting = settings.TEST_DATABASE_URL
    saved_env = os.environ.get("TEST_DATABASE_URL")
    settings.TEST_DATABASE_URL = template_url
    os.environ["TEST_DATABASE_URL"] = template_url
    try:
        command.upgrade(template_cfg, "head")
    finally:
        settings.TEST_DATABASE_URL = saved_setting
        if saved_env is not None:
            os.environ["TEST_DATABASE_URL"] = saved_env
        else:
            os.environ.pop("TEST_DATABASE_URL", None)
    return template_file


def _dispose_async_engine():
    """Dispose of the app's async engine so its pooled connections let go of
    the current test database before we replace it.

    This used to bracket the dispose with two ``gc.collect()`` calls and a
    ``sleep(0.1)`` "to ensure SQLite releases file locks". With the full app
    imported (~4500 modules) each collection costs ~150ms, so that was ~0.4s
    per call and it runs twice per test — roughly a third of every test's
    wall time on the sqlite leg, and nearly all of it for unit tests. It is
    also unnecessary: the old file is unlinked and a fresh copy put in its
    place, so any connection a test leaked keeps its own orphaned inode and
    can neither lock nor corrupt the next test's database.
    """
    from app.dependencies import engine
    from tests.fixtures.client import stop_test_loop
    import asyncio

    async def _dispose():
        await engine.dispose()

    # A test_client loop must release its pooled connections (on its own
    # loop) and stop before the engine they belong to is disposed; the
    # dispose runs even if that stop fails. A failed dispose is raised (once
    # the abandoned sqlite threads are stopped): the fixture that called it
    # errors rather than run the test on connections left behind.
    try:
        stop_test_loop()
    finally:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(_dispose())
            finally:
                loop.close()
        finally:
            _stop_abandoned_sqlite_threads()


def _stop_abandoned_sqlite_threads():
    """Stop the aiosqlite threads of connections finished requests left open.

    Each test's TestClient loop (one per request with
    BOW_TEST_PER_REQUEST_LOOP=1) is closed at its end, which cuts off
    fire-and-forget tasks such as the welcome email before their session can
    close. The connection's thread then waits forever, holding its SQLite
    memory: about one per registered user, and over 1 MB of worker memory
    each. No request is running here and the database is about to be replaced,
    so any connection still open belongs to a request that has ended. Stopping
    (not closing) lets the thread finish what it is doing first; SQLite must
    not be closed from outside while its thread is using it.
    """
    import threading

    from aiosqlite.core import Connection

    for thread in threading.enumerate():
        if isinstance(thread, Connection):
            thread._stop_running()


def _pg_admin_engine(sync_url):
    """Autocommit engine on the server's maintenance DB (CREATE/DROP DATABASE
    cannot run inside a transaction or against the database being replaced)."""
    from sqlalchemy import create_engine
    url = make_url(sync_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    return admin, url


def _build_postgres_template(alembic_config):
    """Run the real migration chain once into ``<db>_template`` and return its name.

    The postgres leg used to replay all 250+ alembic revisions on every test:
    ~4s per test locally and ~10s on a hosted runner, which put the whole leg
    well past the job timeout. Like the sqlite leg, we migrate exactly once per
    session (so the chain itself — including its data migrations — stays under
    CI coverage) and then clone the result per test with ``CREATE DATABASE ...
    TEMPLATE``, a server-side file copy that takes a fraction of a second.
    """
    admin, url = _pg_admin_engine(alembic_config.get_main_option("sqlalchemy.url"))
    template_db = f"{url.database}_template"
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{template_db}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{template_db}"'))
    admin.dispose()

    template_url = url.set(database=template_db).render_as_string(hide_password=False)
    template_cfg = Config("alembic.ini")
    template_cfg.set_main_option("sqlalchemy.url", template_url)
    # alembic/env.py resolves the URL from settings.TEST_DATABASE_URL under
    # TESTING (it ignores the config url) — same dance as the sqlite template.
    saved_setting = settings.TEST_DATABASE_URL
    saved_env = os.environ.get("TEST_DATABASE_URL")
    settings.TEST_DATABASE_URL = template_url
    os.environ["TEST_DATABASE_URL"] = template_url
    try:
        command.upgrade(template_cfg, "head")
    finally:
        settings.TEST_DATABASE_URL = saved_setting
        if saved_env is not None:
            os.environ["TEST_DATABASE_URL"] = saved_env
        else:
            os.environ.pop("TEST_DATABASE_URL", None)
    return template_db


class _PostgresInPlaceReset:
    """Give each test a database identical to the session template by
    resetting the same database in place instead of re-cloning it.

    ``DROP DATABASE`` forces a cluster-wide checkpoint (the dropping backend
    waits on ``CheckpointDone``), so a per-test drop+clone costs whatever it
    takes to flush every dirty buffer the other workers' tests just wrote —
    measured at 3-5s per test (up to ~18s) on a busy server. The schema is
    static across tests (nothing runs DDL against the app database), so a
    reset only has to restore the *data*: delete every row, reload the rows
    the data migrations seeded into the template, and put the sequences back.

    Guarded: tables the app created at runtime are dropped, and if the schema
    still differs from the template's (the fingerprint of tables, columns,
    constraints and indexes — a test that re-runs a migration can drop an
    index) the database is re-cloned from the template as before.
    """

    _FINGERPRINT = """
        SELECT md5(string_agg(x, ',' ORDER BY x)) FROM (
            SELECT c.relname::text || ':' || c.relkind::text || ':' || coalesce(string_agg(
                       a.attname::text || '/' || format_type(a.atttypid, a.atttypmod), ';'
                       ORDER BY a.attnum), '') AS x
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
            WHERE n.nspname = 'public'
            GROUP BY c.relname, c.relkind
            UNION ALL
            SELECT conname::text || ':' || pg_get_constraintdef(oid)
            FROM pg_constraint WHERE connamespace = 'public'::regnamespace
            UNION ALL
            SELECT indexdef FROM pg_indexes WHERE schemaname = 'public'
        ) s
    """
    _TABLES = (
        "SELECT quote_ident(tablename) FROM pg_tables "
        "WHERE schemaname = 'public' ORDER BY tablename"
    )

    def __init__(self, sync_url, template_db):
        import io

        from sqlalchemy import create_engine

        url = make_url(sync_url)
        self.db = url.database
        self.template = template_db
        self.admin = create_engine(
            url.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_pre_ping=True,
        )
        self.live = create_engine(url, pool_size=1, max_overflow=0, pool_pre_ping=True)

        template = create_engine(url.set(database=template_db))
        try:
            with template.connect() as conn:
                self.tables = [r[0] for r in conn.execute(text(self._TABLES))]
                self.fingerprint = conn.execute(text(self._FINGERPRINT)).scalar()
                self.sequences = [tuple(r) for r in conn.execute(text(
                    "SELECT quote_ident(schemaname) || '.' || quote_ident(sequencename), last_value "
                    "FROM pg_sequences WHERE schemaname = 'public'"
                ))]
                cursor = conn.connection.dbapi_connection.cursor()
                self.seed = {}
                for table in self.tables:
                    buf = io.StringIO()
                    cursor.copy_expert(f"COPY {table} TO STDOUT", buf)
                    if buf.tell():
                        self.seed[table] = buf.getvalue()
        finally:
            template.dispose()
        self._table_set = set(self.tables)
        self.reclones = 0
        self._reclone()

    def _reclone(self):
        self.live.dispose()
        with self.admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{self.db}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{self.db}" TEMPLATE "{self.template}"'))

    def reset(self):
        import io

        raw = self.live.raw_connection()
        # Shut the door before clearing the room: a writer a test leaked (a
        # background task recording usage, say) reconnects as fast as it is
        # terminated. Our own connection is already in, so it stays usable.
        self._allow_connections(False)
        try:
            cursor = raw.cursor()
            # Sessions a test leaked (an `idle in transaction` indexing job,
            # say) would hold row locks the DELETEs below wait on.
            self._terminate_other_sessions(cursor)
            # Tables the app creates for itself at runtime (APScheduler's job
            # store creates `apscheduler_jobs` on first use) are not part of
            # the template; a fresh clone would not have them either.
            cursor.execute(self._TABLES)
            for (extra,) in cursor.fetchall():
                if extra not in self._table_set:
                    cursor.execute(f"DROP TABLE {extra} CASCADE")
            cursor.execute(self._FINGERPRINT)
            if cursor.fetchone()[0] != self.fingerprint:
                raw.rollback()
                raw.close()
                raw = None
                self.reclones += 1
                self._reclone()
                return
            # replica: skip FK triggers while the rows go and come back.
            cursor.execute(
                "SET LOCAL session_replication_role = replica; "
                + "; ".join(f"DELETE FROM {table}" for table in self.tables)
            )
            for table, rows in self.seed.items():
                cursor.copy_expert(f"COPY {table} FROM STDIN", io.StringIO(rows))
            for sequence, last_value in self.sequences:
                if last_value is None:
                    cursor.execute("SELECT setval(%s, 1, false)", (sequence,))
                else:
                    cursor.execute("SELECT setval(%s, %s, true)", (sequence, last_value))
            raw.commit()
        except BaseException:
            if raw is not None:
                raw.rollback()
            raise
        finally:
            if raw is not None:
                raw.close()
            self._allow_connections(True)

    def _allow_connections(self, allowed):
        with self.admin.connect() as conn:
            conn.execute(text(
                f'ALTER DATABASE "{self.db}" WITH ALLOW_CONNECTIONS {"true" if allowed else "false"}'
            ))

    @staticmethod
    def _terminate_other_sessions(cursor, attempts=200):
        # pg_terminate_backend only signals; wait until the backends are gone.
        # Client sessions only: the DELETEs keep autovacuum busy on this
        # database, and its workers neither block a DELETE nor stay killed.
        for _ in range(attempts):
            # pg_stat_activity is snapshotted once per transaction; without
            # clearing it every retry would re-read the first look.
            cursor.execute("SELECT pg_stat_clear_snapshot()")
            cursor.execute(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                "AND backend_type = 'client backend'"
            )
            if not cursor.fetchone()[0]:
                return
            time.sleep(0.01)
        cursor.execute("SELECT pg_stat_clear_snapshot()")
        cursor.execute(
            "SELECT pid, application_name, backend_start, state, wait_event, left(query, 120) "
            "FROM pg_stat_activity WHERE datname = current_database() "
            "AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
        )
        raise RuntimeError(f"sessions on the test database did not terminate: {cursor.fetchall()}")

    def close(self):
        self.live.dispose()
        self.admin.dispose()


def _drop_postgres_template(alembic_config, template_db):
    admin, _ = _pg_admin_engine(alembic_config.get_main_option("sqlalchemy.url"))
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{template_db}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(scope="session")
def db_template(db_backend, alembic_config):
    """Build the per-session migrated template once and yield its handle: the
    template file for sqlite, a `_PostgresInPlaceReset` over the template
    database for postgres, None for ``external`` (which keeps the per-test
    migration replay because we may not own that server)."""
    if db_backend == "sqlite":
        template_file = _build_sqlite_template(_sqlite_db_file(alembic_config))
        yield template_file
        _remove_sqlite_files(template_file)
    elif db_backend == "postgres":
        template_db = _build_postgres_template(alembic_config)
        resetter = _PostgresInPlaceReset(alembic_config.get_main_option("sqlalchemy.url"), template_db)
        try:
            yield resetter
        finally:
            resetter.close()
            _drop_postgres_template(alembic_config, template_db)
    else:
        yield None


@pytest.fixture(scope="function")
def _fresh_test_database(request, alembic_config, db_backend, db_template):
    """Give the test a fresh, fully migrated, empty database.

    sqlite and postgres clone the session template (see `_build_sqlite_template`
    / `_build_postgres_template`; postgres then resets in place, see
    `_PostgresInPlaceReset`); ``external`` replays the alembic chain into
    the server it was pointed at. In every case the app's async engine is
    disposed first so no pooled connection outlives the database it belongs to.
    """
    if db_backend == "sqlite":
        _dispose_async_engine()
        db_file = _sqlite_db_file(alembic_config)
        _remove_sqlite_files(db_file)
        shutil.copyfile(db_template, db_file)

        yield

        _dispose_async_engine()
        _remove_sqlite_files(db_file)
        return

    if db_backend == "postgres":
        _dispose_async_engine()
        # A corpus test restores its own saved database (see
        # tests/fixtures/dashboard_corpus/reuse.py); going through the empty
        # template first would cost a DROP DATABASE per test, since the two
        # schemas differ.
        if not {"corpus", "migrated_corpus"} & set(request.fixturenames):
            db_template.reset()
        yield
        # Cleanup happens at the START of the next test (or container shutdown).
        return

    # external: reset schema BEFORE the test so it starts from a clean slate,
    # and dispose the engine so the pool drops connections the prior test left
    # closed/aborted — otherwise the next test inherits half-dead conns and gets
    # "underlying connection is closed" on first rollback.
    print("Resetting PostgreSQL schema...")
    _dispose_async_engine()
    _reset_postgres_schema(alembic_config)

    print("Starting migrations...")
    command.upgrade(alembic_config, "head")
    print("Migrations completed!")

    yield


@pytest.fixture(scope="function", autouse=True)
def run_migrations(_fresh_test_database):
    """Every test outside ``tests/unit`` gets a fresh database (``tests/unit/
    conftest.py`` overrides this to make it opt-in via ``@pytest.mark.db``)."""
    yield

@pytest.fixture(scope="function", autouse=True)
def _reset_graph_throttle_state():
    """Graph clients share process-wide throttle pauses and a short-TTL
    listing cache (see app/data_sources/clients/_graph_throttle.py). Both are
    deliberate in production and poison across tests otherwise: a cached
    listing from one test would be served to the next with the same config."""
    try:
        from app.data_sources.clients import _graph_throttle as gt
    except Exception:  # pragma: no cover - import errors surface elsewhere
        yield
        return
    gt.reset_throttle_states()
    gt.listing_cache.clear()
    yield
    gt.reset_throttle_states()
    gt.listing_cache.clear()
