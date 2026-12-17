"""Per-organization code sandbox confinement (AI setting `code_sandbox_confinement`).

Contract:
- Landlock is always applied when the kernel offers it. The setting decides
  only what a run does where the kernel cannot confine it: refuse
  ("required") or run with the remaining isolation ("best_effort");
  "host" (the default) follows BOW_SANDBOX_REQUIRE_LANDLOCK.
- An explicit BOW_SANDBOX_REQUIRE_LANDLOCK=1 is a floor: no organization can
  lower it. The implicit production default is not.
- The organization's choice reaches the real run: on a host without Landlock
  the same code is refused for one organization and runs for another.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.ai.code_execution.sandbox import config
from app.ai.code_execution.sandbox.config import (
    CONFINEMENT_BEST_EFFORT,
    CONFINEMENT_HOST,
    CONFINEMENT_REQUIRED,
    SandboxLimits,
    require_landlock_for_org,
)
from app.models.organization_settings import OrganizationSettings

REPO = Path(__file__).resolve().parents[3]
WITHOUT_LANDLOCK = REPO / "tools" / "agent" / "without_landlock.py"
BACKEND = REPO / "backend"


def _org(choice) -> OrganizationSettings:
    """Settings as an organization stores them after a PUT (FeatureConfig
    dict), or with nothing stored when `choice` is None."""
    if choice is None:
        return OrganizationSettings(config={})
    return OrganizationSettings(config={"code_sandbox_confinement": {
        "value": choice, "name": "Code sandbox confinement", "description": "-",
    }})


def _host(monkeypatch, environment: str, require_env) -> None:
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("BOW_CODE_SANDBOX", "subprocess")
    if require_env is None:
        monkeypatch.delenv("BOW_SANDBOX_REQUIRE_LANDLOCK", raising=False)
    else:
        monkeypatch.setenv("BOW_SANDBOX_REQUIRE_LANDLOCK", require_env)


# (environment, BOW_SANDBOX_REQUIRE_LANDLOCK) → what "host" resolves to, and
# whether the operator locked it on.
HOSTS = [
    ("development", None, False, False),
    ("production", None, True, False),
    ("staging", "0", False, False),
    ("production", "0", False, False),
    ("development", "1", True, True),
    ("production", "1", True, True),
]


@pytest.mark.parametrize("environment,require_env,host_requires,locked", HOSTS)
@pytest.mark.parametrize("choice", [None, CONFINEMENT_HOST, CONFINEMENT_REQUIRED, CONFINEMENT_BEST_EFFORT, "bogus"])
def test_org_choice_resolves_against_the_host_rule(monkeypatch, environment, require_env, host_requires, locked, choice):
    _host(monkeypatch, environment, require_env)
    settings = _org(choice)

    if choice == CONFINEMENT_REQUIRED:
        expected = True
    elif choice == CONFINEMENT_BEST_EFFORT:
        expected = locked  # only an explicit =1 survives an org's best effort
    else:  # unset, host, or an unknown value → the host's own rule
        expected = host_requires

    assert require_landlock_for_org(settings) is expected
    assert SandboxLimits.for_org(settings).require_landlock is expected
    # Everything else about the limits stays the host's.
    env_limits = SandboxLimits.from_env()
    org_limits = SandboxLimits.for_org(settings)
    assert (org_limits.timeout_seconds, org_limits.memory_mb, org_limits.cpu_seconds) == (
        env_limits.timeout_seconds, env_limits.memory_mb, env_limits.cpu_seconds)


def test_no_settings_means_the_host_rule(monkeypatch):
    for environment, require_env, host_requires, _ in HOSTS:
        _host(monkeypatch, environment, require_env)
        assert require_landlock_for_org(None) is host_requires


# ----------------------------------------------------------- a real run

_RUN = textwrap.dedent("""
    import json, sys
    from app.ai.code_execution.code_execution import StreamingCodeExecutor
    from app.ai.code_execution.sandbox import landlock
    from app.schemas.organization_settings_schema import OrganizationSettingsConfig

    choice = sys.argv[1]

    class Settings:
        # The OrganizationSettings.get_config contract (stored value, else
        # the schema default) without the ORM, which this bare process does
        # not configure.
        def get_config(self, key, default=None):
            feature = getattr(OrganizationSettingsConfig(), key, default)
            if key == "code_sandbox_confinement" and choice != "-":
                feature = feature.model_copy(update={"value": choice})
            return feature

    settings = Settings()
    code = (
        "def generate_df(ds_clients, excel_files):\\n"
        "    return pd.DataFrame({'answer': [42]})\\n"
    )
    out = {"abi": landlock.abi_version()}
    try:
        df, _log, _q = StreamingCodeExecutor(organization_settings=settings).execute_code(
            code=code, ds_clients={}, excel_files=[])
        out.update(ran=True, value=int(df["answer"].iloc[0]))
    except Exception as e:
        out.update(ran=False, error=type(e).__name__, message=str(e)[:400])
    print("RESULT " + json.dumps(out))
""")


def _run_without_landlock(choice: str, require_env) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "BOW_SANDBOX_REQUIRE_LANDLOCK"}
    env.update(ENVIRONMENT="production", BOW_CODE_SANDBOX="subprocess", TESTING="true")
    if require_env is not None:
        env["BOW_SANDBOX_REQUIRE_LANDLOCK"] = require_env
    proc = subprocess.run(
        [sys.executable, str(WITHOUT_LANDLOCK), sys.executable, "-c", _RUN, choice],
        cwd=str(BACKEND), env=env, capture_output=True, text=True, timeout=180,
    )
    lines = [l for l in proc.stdout.splitlines() if l.startswith("RESULT ")]
    assert lines, f"no result (exit {proc.returncode}):\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    return json.loads(lines[-1][len("RESULT "):])


def _skip_unless_simulable():
    sys.path.insert(0, str(WITHOUT_LANDLOCK.parent))
    try:
        import without_landlock  # noqa: WPS433
    finally:
        sys.path.pop(0)
    if not without_landlock.supported():
        pytest.skip("needs Linux x86_64/aarch64 to simulate a kernel without Landlock")


@pytest.mark.parametrize("choice,require_env,runs", [
    ("-", None, False),                       # production default: refuse
    (CONFINEMENT_HOST, None, False),
    (CONFINEMENT_REQUIRED, "0", False),        # org tightens a relaxed host
    (CONFINEMENT_BEST_EFFORT, None, True),     # org loosens the implicit default
    (CONFINEMENT_BEST_EFFORT, "1", False),     # …but not an explicit operator floor
])
def test_org_choice_decides_whether_code_runs_on_a_host_without_landlock(choice, require_env, runs):
    _skip_unless_simulable()
    out = _run_without_landlock(choice, require_env)
    assert out["abi"] == 0, out  # the simulated kernel really has no Landlock
    assert out["ran"] is runs, out
    if runs:
        assert out["value"] == 42
    else:
        assert out["error"] == "SandboxUnavailableError", out
