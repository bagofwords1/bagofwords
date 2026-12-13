"""Browser (EUM) and Mobile application discovery for AppDynamics.

The public REST API has no endpoint that lists Browser or Mobile
applications: `/rest/applications` returns APM applications only. The
Controller UI gets the rest from its own `/controller/restui/*` routes, and
that is what this adapter reads — GET only, with the connection's existing
credentials, and never by starting a UI login.

Those routes are PRIVATE. They carry no compatibility promise, may differ by
Controller release, and may want a UI session some deployments will not give
an API identity. So everything here is isolated and defensive:

- one small module, reached through one switch (`eum_discovery` on the
  connection); with it off the client makes no restui request at all;
- each route's outcome is a named status (`ok`, `empty`, `partial`,
  `denied`, `unsupported`, `malformed`, `unavailable`), never a silent empty
  list — "the route is missing" and "there are no apps" are different facts;
- a failed route costs only what it would have provided. Browser apps still
  list when Mobile children are denied, and numeric IDs someone already
  knows keep working without any of this.

Shapes are a minimal reading of what the UI's own clients consume (see
docs/feedback-loops/2026-12-13-appdynamics-eum-discovery-adql.md); they have
not been confirmed against a live Controller.

IDs: a Mobile "container" is the Controller application — its ID is what
`metric-data` and `metrics` accept. Each platform build under it (iOS,
Android) has its own `mobileAppId`, which is NOT an application ID and must
never be sent as one. Every row therefore carries
`controller_application_id`, the one to query with.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

ALL_TYPES_PATH = "restui/applicationManagerUiBean/getApplicationsAllTypes"
MOBILE_PATH = "restui/eumApplications/getAllMobileApplicationsData"
BROWSER_FALLBACK_PATH = "restui/eumApplications/getAllEumApplicationsData"
# The UI's own "last hour" range. The two eumApplications routes require one.
TIME_RANGE = "last_1_hour.BEFORE_NOW.-1.-1.60"

OK, EMPTY, PARTIAL = "ok", "empty", "partial"
DENIED, UNSUPPORTED, MALFORMED, UNAVAILABLE, DISABLED = (
    "denied", "unsupported", "malformed", "unavailable", "disabled",
)
CAPABILITIES = ("browser_applications", "mobile_containers", "mobile_children")

COLUMNS = (
    "kind", "display_name", "controller_application_id", "container_name",
    "mobile_app_id", "platform", "package_name", "discovery_status",
)

_WHY = {
    DENIED: "the Controller refused this identity",
    UNSUPPORTED: "this Controller does not have the route",
    MALFORMED: "the Controller answered in an unexpected shape (often a sign-in page: the route wants a UI session)",
    UNAVAILABLE: "the Controller did not answer",
    DISABLED: "EUM discovery is turned off for this connection",
}

# A fetch returns (status, payload): status is OK or one of the failure
# names above; payload is the decoded JSON when status is OK.
Fetch = Callable[[str, Optional[dict]], Tuple[str, object]]


@dataclass
class Capability:
    status: str
    count: int = 0
    source: str = ""
    detail: str = ""


@dataclass
class Inventory:
    rows: List[dict] = field(default_factory=list)
    capabilities: Dict[str, Capability] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        """Every route answered and nothing had to be flagged — the only
        state worth caching."""
        return (all(c.status in (OK, EMPTY) for c in self.capabilities.values())
                and all(r["discovery_status"] == OK for r in self.rows))

    @property
    def usable(self) -> bool:
        return any(c.status in (OK, EMPTY, PARTIAL) for c in self.capabilities.values())

    def status_rows(self) -> List[dict]:
        return [
            {"capability": name, "status": cap.status, "count": cap.count,
             "source": cap.source, "detail": cap.detail}
            for name, cap in self.capabilities.items()
        ]

    def failure_summary(self) -> str:
        parts = [
            f"{name.replace('_', ' ')}: {cap.status} ({_WHY.get(cap.status, cap.detail or cap.status)})"
            for name, cap in self.capabilities.items() if cap.status not in (OK, EMPTY)
        ]
        return "; ".join(parts)


def disabled_inventory() -> Inventory:
    return Inventory(capabilities={
        name: Capability(DISABLED, detail=_WHY[DISABLED]) for name in CAPABILITIES
    })


def _positive_int(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
        return int(value)
    return None


def _text(value) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _named_apps(items, id_keys=("id",)) -> Optional[Dict[int, Optional[str]]]:
    """`[{id, name}, ...]` as `{id: name}`, first entry per ID. None when
    `items` is not a list. Entries without a usable ID are skipped: an ID is
    the only thing a row is good for."""
    if not isinstance(items, list):
        return None
    out: Dict[int, Optional[str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        app_id = next((i for i in (_positive_int(item.get(k)) for k in id_keys) if i), None)
        if app_id is None or app_id in out:
            continue
        out[app_id] = _text(item.get("name"))
    return out


def _children_by_parent(items) -> Optional[Dict[int, Dict[int, dict]]]:
    """`[{applicationId, children: [{mobileAppId, platform, name}]}]` as
    `{parent_id: {mobile_app_id: child}}`. Repeated parents are merged and a
    repeated child is kept once, so nothing is ever counted twice."""
    if not isinstance(items, list):
        return None
    out: Dict[int, Dict[int, dict]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        parent = _positive_int(item.get("applicationId"))
        if parent is None:
            continue
        children = out.setdefault(parent, {})
        raw = item.get("children")
        for child in raw if isinstance(raw, list) else []:
            if not isinstance(child, dict):
                continue
            child_id = _positive_int(child.get("mobileAppId"))
            if child_id is None or child_id in children:
                continue
            children[child_id] = {"platform": _text(child.get("platform")), "package_name": _text(child.get("name"))}
    return out


def _row(kind, name, app_id, *, container=None, child_id=None, platform=None, package=None, status=OK) -> dict:
    return {
        "kind": kind, "display_name": name, "controller_application_id": app_id,
        "container_name": container, "mobile_app_id": child_id, "platform": platform,
        "package_name": package, "discovery_status": status,
    }


def discover(fetch: Fetch) -> Inventory:
    """Read the inventory through `fetch`. At most three GETs."""
    caps: Dict[str, Capability] = {}
    rows: List[dict] = []

    status, payload = fetch(ALL_TYPES_PATH, None)
    browser = containers = None
    if status == OK:
        if not isinstance(payload, dict) or not ({"eumWebApplications", "mobileAppContainers"} & set(payload)):
            status = MALFORMED
        else:
            browser = _named_apps(payload.get("eumWebApplications", []))
            containers = _named_apps(payload.get("mobileAppContainers", []))

    if browser is not None:
        caps["browser_applications"] = Capability(OK if browser else EMPTY, len(browser), "all_types")
    else:
        # The Browser-only route is a compatibility fallback. It lists apps
        # by activity in a time range, so it can only ever be "partial".
        fb_status, fb_payload = fetch(BROWSER_FALLBACK_PATH, {"time-range": TIME_RANGE})
        browser_fb = _named_apps(fb_payload, id_keys=("id", "applicationId")) if fb_status == OK else None
        if browser_fb is not None:
            browser = browser_fb
            caps["browser_applications"] = Capability(
                PARTIAL, len(browser), "browser_fallback",
                "Fallback route: lists apps active in the last hour only; apps without traffic are missing.",
            )
        else:
            failed = status if status != OK else MALFORMED
            # Report the main route's failure; the fallback only adds "and
            # that did not work either".
            caps["browser_applications"] = Capability(failed, 0, "all_types", _WHY.get(failed, ""))

    if containers is not None:
        caps["mobile_containers"] = Capability(OK if containers else EMPTY, len(containers), "all_types")
    else:
        failed = status if status != OK else MALFORMED
        caps["mobile_containers"] = Capability(failed, 0, "all_types", _WHY.get(failed, ""))

    for app_id, name in (browser or {}).items():
        rows.append(_row("browser", name, app_id))

    m_status, m_payload = fetch(MOBILE_PATH, {"time-range": TIME_RANGE})
    children = _children_by_parent(m_payload) if m_status == OK else None
    if m_status == OK and children is None:
        m_status = MALFORMED
    if children is not None:
        n = sum(len(c) for c in children.values())
        caps["mobile_children"] = Capability(OK if n else EMPTY, n, "mobile")
    else:
        caps["mobile_children"] = Capability(m_status, 0, "mobile", _WHY.get(m_status, ""))

    known = containers or {}
    for parent, name in known.items():
        kids = (children or {}).get(parent)
        if not kids:
            # The container is real and queryable by its ID; what is under
            # it is unknown — which is not the same as "nothing".
            flag = f"children_{m_status}" if children is None else "no_children_reported"
            rows.append(_row("mobile", name, parent, container=name, status=flag))
            continue
        for child_id, child in kids.items():
            rows.append(_row("mobile", name, parent, container=name, child_id=child_id,
                             platform=child["platform"], package=child["package_name"]))
    for parent, kids in (children or {}).items():
        if parent in known:
            continue
        # The children route names a parent the container list did not. The
        # parent ID comes from the Controller, so the rows are usable; the
        # missing name is left missing rather than made up.
        flag = "parent_unlisted" if containers is not None else f"containers_{caps['mobile_containers'].status}"
        for child_id, child in kids.items():
            rows.append(_row("mobile", None, parent, child_id=child_id, platform=child["platform"],
                             package=child["package_name"], status=flag))

    rows.sort(key=lambda r: (r["kind"], r["controller_application_id"], r["mobile_app_id"] or 0))
    return Inventory(rows=rows, capabilities={name: caps[name] for name in CAPABILITIES})
