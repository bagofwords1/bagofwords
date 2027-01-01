"""A chat tool whose module cannot be imported is skipped with a log line, so an
import cycle silently takes the tool away from the agent. Whether there is one
depends on what was imported first: this starts as the server does."""
import subprocess
import sys

_START = """
import pkgutil, sys
from app.settings.config import settings
settings.TESTING = True
import main
from app.ai.tools import implementations
names = [m.name for m in pkgutil.iter_modules(implementations.__path__)]
print("MISSING", [n for n in names if f"{implementations.__name__}.{n}" not in sys.modules])
"""


def test_a_starting_server_loads_every_tool():
    out = subprocess.run([sys.executable, "-c", _START], capture_output=True, text=True)
    assert "failed to import" not in out.stdout + out.stderr
    assert "MISSING []" in out.stdout, out.stderr[-2000:]
