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
                                  An organization can override it for its own
                                  runs (AI setting `landlock`),
                                  but cannot turn off an explicit 1 here.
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


# Per-organization setting (OrganizationSettingsConfig.landlock):
# "default" follows BOW_SANDBOX_REQUIRE_LANDLOCK, "yes" refuses to run code
# where the kernel cannot confine it, "no" runs it with the remaining isolation
# (separate process, scrubbed environment, rlimits, kill timeout). Landlock is
# applied whenever the kernel offers it, whatever the setting. An explicit
# BOW_SANDBOX_REQUIRE_LANDLOCK=1 wins over "no".
ORG_LANDLOCK_KEY = "landlock"
LANDLOCK_CHOICES = ("default", "yes", "no")


def host_requires_landlock() -> bool:
    """The host's own answer: BOW_SANDBOX_REQUIRE_LANDLOCK, else on outside
    development."""
    return os.environ.get(
        "BOW_SANDBOX_REQUIRE_LANDLOCK",
        "1" if _is_production() else "0",
    ).strip() == "1"


def host_locks_landlock() -> bool:
    """An operator set BOW_SANDBOX_REQUIRE_LANDLOCK=1 explicitly: no
    organization can turn it off. The implicit production default is not a
    lock."""
    return (os.environ.get("BOW_SANDBOX_REQUIRE_LANDLOCK") or "").strip() == "1"


def org_landlock_choice(organization_settings) -> str:
    """The organization's choice; "default" when unset, unreadable or unknown."""
    if organization_settings is None:
        return "default"
    try:
        cfg = organization_settings.get_config(ORG_LANDLOCK_KEY)
    except Exception:
        return "default"
    value = cfg.get("value") if isinstance(cfg, dict) else getattr(cfg, "value", cfg)
    value = value.strip().lower() if isinstance(value, str) else ""
    return value if value in LANDLOCK_CHOICES else "default"


def require_landlock_for_org(organization_settings) -> bool:
    """Whether a run for this organization must refuse without Landlock."""
    choice = org_landlock_choice(organization_settings)
    if choice == "yes":
        return True
    if choice == "no":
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
