#!/usr/bin/env python3
"""Serve the backend for the per-tile dashboard loop
(docs/feedback-loops/2026-12-04-dashboard-per-tile-loading.md).

Like `python main.py`, plus what the loop needs:
- an enterprise license (per-user sign-in on a connection, as Power BI
  with OBO uses, is license-gated);
- migrations to head before serving;
- a fixed encryption key (stored credentials survive restarts).

    cd backend && BOW_ENCRYPTION_KEY=<fernet key> TESTING=true ENVIRONMENT=production \
      TEST_DATABASE_URL=sqlite:///db/runjobs.db \
      uv run python ../tools/agent/dashboard_tiles_serve.py [--port 8000] [--workers 1]

`--workers N` (N > 1) runs N uvicorn workers to check that jobs run in any
worker and the stream reaches a reader on another.
"""
import argparse
import os
import pathlib
import sys

BACKEND = pathlib.Path(__file__).resolve().parents[2] / "backend"


def _patch_license():
    from app.ee import license as lic

    lic._get_license_key = lambda: "sandbox"
    lic._validate_license_key = lambda key: lic.LicenseInfo(
        licensed=True, tier="enterprise", org_name="per-tile-sandbox",
        features=["rls", "custom_roles", "audit_logs"],
    )
    lic.clear_license_cache()


def app_factory():
    """uvicorn --factory entry (one per worker)."""
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    _patch_license()
    from main import app

    return app


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--workers", type=int, default=1)
    args = p.parse_args()
    if not os.environ.get("BOW_ENCRYPTION_KEY"):
        sys.exit("Set BOW_ENCRYPTION_KEY to a fixed Fernet key: stored credentials depend on it.")
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    from alembic.config import Config

    from alembic import command
    command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")

    import uvicorn

    if args.workers > 1:
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        uvicorn.run("dashboard_tiles_serve:app_factory", factory=True, host="0.0.0.0", port=args.port,
                    workers=args.workers, log_level="info")
    else:
        uvicorn.run(app_factory(), host="0.0.0.0", port=args.port, log_level="info")


if __name__ == "__main__":
    main()
