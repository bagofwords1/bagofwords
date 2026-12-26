"""Auto-discover and export all Tool implementations.

This avoids having to manually update this file whenever a new tool is added.
"""

import importlib
import logging
import pkgutil
import sys
import inspect

from app.ai.tools.base import Tool

logger = logging.getLogger(__name__)

# Import all submodules to ensure classes are loaded
for module_info in pkgutil.iter_modules(__path__, __name__ + "."):
    try:
        importlib.import_module(module_info.name)
    except Exception as exc:
        # A module that fails to import is skipped, so its tools are simply
        # absent from the registry. Say so: a silent skip hides a broken tool.
        logger.warning(
            "Tool module %s failed to import and is skipped: %s: %s",
            module_info.name, type(exc).__name__, exc,
        )
        continue

# Build __all__ dynamically from loaded modules
__all__ = []
for module_name, module in list(sys.modules.items()):
    if not module_name.startswith(__name__):
        continue
    try:
        for name, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, Tool) and obj is not Tool:
                globals()[name] = obj
                __all__.append(name)
    except Exception:
        continue