# Feedback Loop — per-organization Landlock setting

Request: "the landlock can be an AI setting, not env? … I want to be able to
modify it per org … just yes/no/default … call it landlock".

Before this change, whether generated code may run without Landlock was
decided only by the process-wide `BOW_SANDBOX_REQUIRE_LANDLOCK` (required
outside development). On a host whose kernel lacks Landlock ABI 4, code
execution was refused for every organization.

## The setting

AI settings → Sandbox → **Landlock**: `default` / `yes` / `no`
(`OrganizationSettingsConfig.landlock`).

| Value | Kernel with Landlock ABI 4 | Kernel without it |
|---|---|---|
| `default` | confined | follows `BOW_SANDBOX_REQUIRE_LANDLOCK` (refused in production) |
| `yes` | confined | refused (`SandboxUnavailableError`) |
| `no` | confined | runs in a separate process with rlimits and a kill timeout only |

Landlock is always applied when the kernel offers it. An **explicit**
`BOW_SANDBOX_REQUIRE_LANDLOCK=1` wins over `no` (PUT returns 400, and the run
ignores it).

## Root cause

- `SandboxLimits.from_env()` (`backend/app/ai/code_execution/sandbox/config.py`)
  was the only source of `require_landlock`, and the executor
  (`StreamingCodeExecutor._execute_sandboxed` in `code_execution.py`) used it
  with no organization input.
- The flag already travels per job (`sandbox/runner.py` packs `limits` into the
  job; `sandbox/child.py` checks it), so the fix is to resolve it per org at that
  call site: `SandboxLimits.for_org(settings)` → `require_landlock_for_org()`.

## Loop A — deterministic (no external services)

`tools/agent/without_landlock.py` installs a seccomp filter that makes the
Landlock syscalls return ENOSYS and execs a command. Every child inherits
it, so sandbox children see Landlock ABI 0, as on an old kernel.

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/unit/test_sandbox_org_landlock.py -p no:randomly
uv run pytest tests/e2e/rbac/test_landlock_setting.py -m e2e --db=sqlite
```

`test_org_choice_decides_whether_code_runs_on_a_host_without_landlock` runs a
real `execute_code` under the simulated kernel in `ENVIRONMENT=production`.
With the executor reverted to `SandboxLimits.from_env()`, the two org-driven
cases fail (`yes` on a relaxed host still runs; `no` is still refused). With the
fix: 42 unit tests and 8 e2e tests pass.

## Loop B — live UI

```bash
BOW_AGENT_BACKEND_WRAPPER="python3 $PWD/tools/agent/without_landlock.py" tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py && uv run python ../tools/agent/seed_org.py --invite member@example.com
cd ../frontend && node ../docs/feedback-loops/2026-12-17-org-landlock-setting.verify.mjs <outDir>
```

The script picks each value from the dropdown, checks the stored value over
HTTP, checks that a member gets 403 and an unknown value gets 400, and renders
the page in Hebrew. For the final simplified UI, only the screenshot
(`media/pr/ai-amazing-meitner-sgro02/after.png`) was captured; the script was
not re-run.

## Not covered

- A real old kernel: the seccomp simulation stands in for it.
- An LLM-driven chat turn.
- Demo-data generation and office conversion: they have no org settings in
  scope and keep the host rule.
