"""Skip live LLM tests whose configured API key the provider rejects.

An expired key in integrations.json says nothing about our clients, so it should
not fail the run. It does remove coverage, so each rejected provider is reported
in the summary, and as a warning annotation on GitHub Actions.
"""
import os

import pytest

_LLM_TEST_FILE = "llm_clients.py"
_rejected_providers = pytest.StashKey[set]()


@pytest.hookimpl(wrapper=True)
def pytest_pyfunc_call(pyfuncitem):
    try:
        return (yield)
    except Exception as exc:
        # Only 401: a 403, 404 or 429 can be a real problem with the request.
        if pyfuncitem.path.name != _LLM_TEST_FILE or getattr(exc, "status_code", None) != 401:
            raise
        provider = pyfuncitem.funcargs.get("provider", "unknown")
        pyfuncitem.config.stash.setdefault(_rejected_providers, set()).add(provider)
        pytest.skip(f"{provider}: API key rejected (401), check integrations.json")


def pytest_terminal_summary(terminalreporter, config):
    for provider in sorted(config.stash.get(_rejected_providers, ())):
        message = f"{provider} LLM tests skipped: API key rejected (401), check integrations.json"
        prefix = "::warning title=LLM key rejected::" if os.getenv("GITHUB_ACTIONS") == "true" else "WARNING: "
        terminalreporter.write_line(f"{prefix}{message}")
