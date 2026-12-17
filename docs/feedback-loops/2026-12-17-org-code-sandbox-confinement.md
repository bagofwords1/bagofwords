# Feedback Loop — "the landlock can be an AI setting, not env? … I want to be able to modify it per org"

Before this change, whether generated code may run without Landlock
confinement was decided only by the process-wide env var
`BOW_SANDBOX_REQUIRE_LANDLOCK` (default: required outside development). On a
host whose kernel lacks Landlock ABI 4, every organization's code execution
was refused, and nothing in the product could change that per organization.
The claim validated here: an org admin can now choose, from AI settings, what
*their* runs do on such a host, the choice reaches the real sandboxed run, and
an operator can still pin a floor no organization can lower.

## Root cause (validated)

- `SandboxLimits.from_env()` (`backend/app/ai/code_execution/sandbox/config.py`)
  read `BOW_SANDBOX_REQUIRE_LANDLOCK` and was the only source of
  `require_landlock`.
- The executor built its limits from it with no organization input:
  `backend/app/ai/code_execution/code_execution.py` (`limits=` in
  `StreamingCodeExecutor._execute_sandboxed`, ~line 2792).
- The flag is already per job: the runner packs `limits` into each job
  (`sandbox/runner.py`, `"limits": {**limits.as_dict()}`) and the child decides
  on its own (`sandbox/child.py:364,378`). The zygote never applies Landlock.
  So the setting could be made per organization without any host-level change.

## Design

`OrganizationSettingsConfig.code_sandbox_confinement` (AI settings → Sandbox):

| Choice | Runs on a host **with** Landlock ABI 4 | Runs on a host **without** it |
|---|---|---|
| `host` (default) | confined | follows `BOW_SANDBOX_REQUIRE_LANDLOCK` (refused in production) |
| `required` | confined | refused (`SandboxUnavailableError`) |
| `best_effort` | confined | runs with the remaining isolation (process, scrubbed env, rlimits, kill timeout) |

Landlock is always applied when available; the choice only decides the
unavailable case. An **explicit** `BOW_SANDBOX_REQUIRE_LANDLOCK=1` is a floor:
`best_effort` is refused on PUT (400) and ignored at run time. The implicit
production default is not a floor.

## Loop A — deterministic reproduction (no external services)

`tools/agent/without_landlock.py` installs a seccomp filter that makes the
three Landlock syscalls return ENOSYS, then execs a command. Every process it
starts inherits that, so sandbox children see **Landlock ABI 0** exactly as on
an old kernel — on any modern Linux x86_64/aarch64 host, no kernel change.

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/unit/test_sandbox_org_confinement.py -p no:randomly
uv run pytest tests/e2e/rbac/test_code_sandbox_confinement.py -m e2e --db=sqlite
```

`test_org_choice_decides_whether_code_runs_on_a_host_without_landlock` runs a
real `StreamingCodeExecutor.execute_code` under the simulated kernel, in
`ENVIRONMENT=production`, for each (choice, env) pair.

**Before the fix** (executor building limits with `SandboxLimits.from_env()`):

```
FAILED ...[required-0-False]       # org asked for required on a relaxed host: code ran anyway
FAILED ...[best_effort-None-True]  # org chose best effort: still SandboxUnavailableError
2 failed, 3 passed
```

**After:**

```
tests/unit/test_sandbox_org_confinement.py   36 passed
tests/e2e/rbac/test_code_sandbox_confinement.py  16 passed
```

## Loop B — live stack on the simulated kernel

```bash
BOW_AGENT_BACKEND_WRAPPER="python3 $PWD/tools/agent/without_landlock.py" tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py && uv run python ../tools/agent/seed_org.py --invite member@example.com
cd ../frontend && node ../docs/feedback-loops/2026-12-17-org-code-sandbox-confinement.verify.mjs <outDir>
# cloud sandbox with a different pinned Playwright: prefix BOW_CHROMIUM=/opt/pw-browsers/chromium
```

DevBox: the backend is owned by `bow-stack`, which has no wrapper hook; run
Loop A there, or a separate backend under the wrapper on another port.

Backend startup log on the simulated kernel (the message now names the org
setting as a remedy):

```
Code execution is disabled on this host for organizations that require sandbox
confinement (the default): ... offers Landlock ABI 0; TCP confinement needs ABI 4.
Upgrade the host kernel ..., set BOW_SANDBOX_REQUIRE_LANDLOCK=0, or set the
organization's AI setting 'Code sandbox confinement' to 'When available' ...
```

Observed (`verify.mjs`):

```
PASS  host kernel has no Landlock (simulated)  {"landlock_abi":0,"available":false,"host_requires":true,...}
PASS  default choice follows the host rule: required, cannot run
PASS  UI shows the host cannot confine
PASS  UI says code cannot run
PASS  UI selects When available
PASS  API: best_effort → not required, can run
PASS  choice persists across reload
PASS  API: required → required, cannot run
PASS  member PUT is refused with 403
PASS  member reads the status; choice unchanged
PASS  unknown value is refused with 400
PASS  Hebrew page renders RTL
14/14 checks passed
```

Screenshots: `media/pr/ai-amazing-meitner-sgro02/` (`before.png`,
`after-host.png`, `after-best-effort.png`, `after-best-effort-he.png`).

## The fix

- `sandbox/config.py`: `code_sandbox_confinement` choices,
  `host_requires_landlock()`, `host_locks_landlock()`,
  `require_landlock_for_org()`, `SandboxLimits.for_org()`.
- `code_execution.py`: the executor's run uses `SandboxLimits.for_org(self.organization_settings)`.
- `organization_settings_schema.py`: the setting (default `host`).
- `organization_settings_service.py`: PUT validation (400 on unknown value, or
  `best_effort` under an explicit operator floor). `manage_settings` gates it
  and the existing `settings.updated` audit entry records the changed key.
- `routes/organization_settings.py`: `GET /organization/code_sandbox`
  (capability, host rule, choice, effective rule, `can_run`).
- `sandbox/runner.py`: `confinement_status()`; remedy text names the setting.
- `main.py`: startup message scoped to organizations that require confinement.
- UI: `frontend/components/settings/CodeSandboxConfinementSetting.vue`, placed
  first in AI settings → Sandbox; en/es/he strings.

## What this proves / regression notes

- The org choice reaches the child process of a real run, in both directions
  (tighten a relaxed host; loosen the implicit production default), and an
  explicit operator floor holds.
- Not changed, deliberately: demo-data generation (`services/demo_data/generator.py`)
  and office conversion (`_office_convert.py`) run without org settings and
  keep the host rule.
- Not verified here: a real old kernel (the seccomp simulation is the
  boundary), and an LLM-driven chat turn on the live stack (no LLM key in this
  sandbox; Loop A drives the same executor directly).
- Regression suites run alongside: sandbox unit suites 181 passed / 1 skipped
  (`test_sandbox_review_repro.py:173`, skips because this host *does* provide
  confinement — pre-existing), settings/context-profile/new e2e 51 passed.
