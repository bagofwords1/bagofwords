"""Tool auto-discovery skips a tool module that fails to import - and says so.

A broken tool module must not take the other tools down with it, but a silent
skip means a tool quietly disappears from the registry. The contract: every
other tool still loads, and a warning names the module and the error.
"""
import importlib
import logging
import pkgutil

import pytest

import app.ai.tools.implementations as implementations


@pytest.mark.parametrize("error", [ImportError("cannot import name 'Gone'"), RuntimeError("boom at import")])
def test_a_tool_module_that_fails_to_import_is_skipped_with_a_warning(monkeypatch, caplog, error):
    # Discovery walks the package in this order; break the first module so
    # that every other one comes after the failure.
    order = [m.name for m in pkgutil.iter_modules(implementations.__path__, implementations.__name__ + ".")]
    assert len(order) > 2, "expected several tool modules"
    broken, after = order[0], order[1:]
    real_import = importlib.import_module
    attempted = []

    def _import(name, *args, **kwargs):
        attempted.append(name)
        if name == broken:
            raise error
        return real_import(name, *args, **kwargs)

    try:
        with monkeypatch.context() as patched, caplog.at_level(logging.WARNING, logger=implementations.__name__):
            patched.setattr(importlib, "import_module", _import)
            importlib.reload(implementations)

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING and broken in r.getMessage()]
        assert len(warnings) == 1, [r.getMessage() for r in caplog.records]
        assert type(error).__name__ in warnings[0].getMessage()
        # Discovery carried on: every module after the broken one was still imported.
        assert attempted[0] == broken
        assert [name for name in attempted if name in after] == after
    finally:
        importlib.reload(implementations)
