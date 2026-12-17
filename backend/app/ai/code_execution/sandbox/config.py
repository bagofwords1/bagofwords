"""Sandbox configuration, read from the environment.

All knobs are process-level (ops-facing), not per-organization: they describe
what the host can enforce, which is a deployment property.

    BOW_CODE_SANDBOX              subprocess (default) | inprocess
                                  `inprocess` is the pre-sandbox behavior
                                  (exec() inside the API worker), for local
                                  development only: refused unless
                                  ENVIRONMENT names a development
                                  environment (development, dev, test,
                                  testing); unset means development.
    BOW_SANDBOX_TIMEOUT_SECONDS   wall-clock budget per execution; the child
                                  is SIGKILLed when it is exceeded. Default 600.
    BOW_SANDBOX_MEMORY_MB         RLIMIT_AS for the child. 0 disables.
                                  Default 4096.
    BOW_SANDBOX_CPU_SECONDS       RLIMIT_CPU for the child. 0 disables.
                                  Default = timeout.
    BOW_SANDBOX_REQUIRE_LANDLOCK  1 → require filesystem and TCP confinement.
                                  Defaults to 0 in development, 1 elsewhere.
                                  An organization can change this for its own
                                  runs (AI settings, `code_sandbox_confinement`,
                                  see `require_landlock_for_org`), except that
                                  an explicit 1 here is a floor no organization
                                  can lower.
    BOW_SANDBOX_MAX_RESULT_MB     Maximum child result sent to the API worker.
                                  Default 128 MB.
    BOW_SANDBOX_MAX_RESULT_CELLS  Maximum values (rows x columns, nested values
                                  included) in a returned DataFrame. Bounds
                                  what decoding costs the API worker, whatever
                                  the payload size. Default: one per 8 bytes of
                                  BOW_SANDBOX_MAX_RESULT_MB (~16.7M at 128 MB).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Optional

from app.settings.environments import DEVELOPMENT_ENVIRONMENTS


MODE_SUBPROCESS = "subprocess"
MODE_INPROCESS = "inprocess"

DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_MEMORY_MB = 4096
DEFAULT_MAX_RESULT_MB = 128


def _int_env(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, int(str(raw).strip()))
    except ValueError:
        return default


def _is_production() -> bool:
    """Fail closed: any ENVIRONMENT other than a development name counts as
    production (" production", "prod", "staging", "" included). Unset is
    development."""
    return os.environ.get("ENVIRONMENT", "development").strip().lower() not in DEVELOPMENT_ENVIRONMENTS


def sandbox_mode() -> str:
    raw = (os.environ.get("BOW_CODE_SANDBOX") or MODE_SUBPROCESS).strip().lower()
    return MODE_INPROCESS if raw == MODE_INPROCESS else MODE_SUBPROCESS


def inprocess_refusal_reason() -> str:
    """Why code must not run in process here, or "" when it may.

    In process, generated code shares the API worker with every credential
    and client object, so none of the sandbox's guarantees hold; that mode is
    for local development only."""
    if sandbox_mode() != MODE_INPROCESS:
        return ""
    if not _is_production():
        return ""
    return (
        "BOW_CODE_SANDBOX=inprocess runs generated code inside the API worker, "
        "without the sandbox, and is refused outside development "
        "(ENVIRONMENT is not development, dev, test or testing)"
    )


# Per-organization choice (OrganizationSettingsConfig.code_sandbox_confinement).
# Landlock is always applied when the kernel offers it; the choice only decides
# what happens when it does not: refuse to run, or run with the remaining
# isolation (separate process, scrubbed environment, rlimits, kill timeout).
ORG_CONFINEMENT_KEY = "code_sandbox_confinement"
CONFINEMENT_HOST = "host"            # follow BOW_SANDBOX_REQUIRE_LANDLOCK
CONFINEMENT_REQUIRED = "required"    # refuse to run without Landlock ABI 4
CONFINEMENT_BEST_EFFORT = "best_effort"  # run without it when unavailable
CONFINEMENT_CHOICES = (CONFINEMENT_HOST, CONFINEMENT_REQUIRED, CONFINEMENT_BEST_EFFORT)


def host_requires_landlock() -> bool:
    """The host's own answer: BOW_SANDBOX_REQUIRE_LANDLOCK, else on outside
    development."""
    return os.environ.get(
        "BOW_SANDBOX_REQUIRE_LANDLOCK",
        "1" if _is_production() else "0",
    ).strip() == "1"


def host_locks_landlock() -> bool:
    """An operator set BOW_SANDBOX_REQUIRE_LANDLOCK=1 explicitly: a floor no
    organization setting can lower. The implicit production default is not a
    lock, so an organization may still choose best effort there."""
    return (os.environ.get("BOW_SANDBOX_REQUIRE_LANDLOCK") or "").strip() == "1"


def normalize_confinement_choice(value) -> Optional[str]:
    """The stored choice, or None when it is not one of CONFINEMENT_CHOICES."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    return v if v in CONFINEMENT_CHOICES else None


def org_confinement_choice(organization_settings) -> str:
    """The organization's choice; CONFINEMENT_HOST when unset, unreadable or
    unknown (fail toward the host's rule)."""
    if organization_settings is None:
        return CONFINEMENT_HOST
    try:
        cfg = organization_settings.get_config(ORG_CONFINEMENT_KEY)
    except Exception:
        return CONFINEMENT_HOST
    value = cfg.get("value") if isinstance(cfg, dict) else getattr(cfg, "value", cfg)
    return normalize_confinement_choice(value) or CONFINEMENT_HOST


def require_landlock_for_org(organization_settings) -> bool:
    """Whether a run for this organization must refuse without Landlock.

    host → the host's rule; required → always; best_effort → no, unless the
    operator locked it on with an explicit BOW_SANDBOX_REQUIRE_LANDLOCK=1."""
    choice = org_confinement_choice(organization_settings)
    if choice == CONFINEMENT_REQUIRED:
        return True
    if choice == CONFINEMENT_BEST_EFFORT:
        return host_locks_landlock()
    return host_requires_landlock()


@dataclass(frozen=True)
class SandboxLimits:
    timeout_seconds: int
    memory_mb: int
    cpu_seconds: int
    require_landlock: bool
    max_result_mb: int = DEFAULT_MAX_RESULT_MB
    max_result_cells: int = 0  # 0 → derived from max_result_mb

    def __post_init__(self):
        if self.max_result_cells <= 0:
            object.__setattr__(self, "max_result_cells", self.max_result_mb * 1024 * 1024 // 8)

    @classmethod
    def from_env(cls) -> "SandboxLimits":
        timeout = _int_env("BOW_SANDBOX_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS, minimum=1)
        return cls(
            timeout_seconds=timeout,
            memory_mb=_int_env("BOW_SANDBOX_MEMORY_MB", DEFAULT_MEMORY_MB),
            cpu_seconds=_int_env("BOW_SANDBOX_CPU_SECONDS", timeout),
            require_landlock=host_requires_landlock(),
            max_result_mb=_int_env("BOW_SANDBOX_MAX_RESULT_MB", DEFAULT_MAX_RESULT_MB, minimum=1),
            max_result_cells=_int_env("BOW_SANDBOX_MAX_RESULT_CELLS", 0),
        )

    @classmethod
    def for_org(cls, organization_settings) -> "SandboxLimits":
        """from_env with the organization's confinement choice applied."""
        return replace(cls.from_env(), require_landlock=require_landlock_for_org(organization_settings))

    def with_timeout(self, seconds: Optional[int]) -> "SandboxLimits":
        """Raise the wall-clock budget for one run (a backgroundable tool's
        run may outlive the default). Never lowers it; the CPU budget follows
        only when it was tied to the wall clock."""
        if not seconds or int(seconds) <= self.timeout_seconds:
            return self
        seconds = int(seconds)
        cpu = seconds if self.cpu_seconds == self.timeout_seconds else self.cpu_seconds
        return replace(self, timeout_seconds=seconds, cpu_seconds=cpu)

    def as_dict(self) -> dict:
        return {
            "timeout_seconds": self.timeout_seconds,
            "memory_mb": self.memory_mb,
            "cpu_seconds": self.cpu_seconds,
            "require_landlock": self.require_landlock,
            "max_result_mb": self.max_result_mb,
            "max_result_cells": self.max_result_cells,
        }
