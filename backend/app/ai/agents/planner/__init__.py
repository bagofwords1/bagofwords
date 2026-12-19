import logging
import os

from .planner_v3 import PlannerV3

__all__ = ["PlannerV3"]

# BOW_PLANNER=v2 used to switch the agent to the JSON-envelope planner. That
# planner is gone, so a deployment that still sets it would silently run v3:
# say so once per process instead.
if os.environ.get("BOW_PLANNER", "").strip().lower() in ("v2", "2"):
    logging.getLogger(__name__).warning(
        "BOW_PLANNER=v2 is no longer supported: the v2 planner was removed and "
        "PlannerV3 is always used. Unset BOW_PLANNER."
    )
