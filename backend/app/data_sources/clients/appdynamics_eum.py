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
    "mobile_app_id", "platform", "package_name", "discovery_status", "coverage",
    "total_apps",
)
# `coverage` is the same on every row of one answer: COMPLETE only when every
# part of the inventory was read in full. A part that was not gets a row of
# its own (kind GAP, no IDs), so an answer with no apps in it still says so.
COMPLETE, GAP = "complete", "coverage_gap"
# When the row limit leaves apps out, the answer says so the same way: a GAP
# row named ROW_LIMIT with status TRUNCATED. `total_apps` is how many apps
# the inventory holds, on every row, so a caller knows what limit fits them.
ROW_LIMIT, TRUNCATED = "row_limit", "truncated"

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

    def table_rows(self, limit: Optional[int] = None) -> List[dict]:
        """The rows of `eum_applications`: one per part that could not be read
        in full (first, so a row limit never hides them), then the apps.

        At most `limit` rows. When that leaves apps out, the first row says
        so and coverage is partial: a cut inventory is not a complete one.
        """
        gaps = [
            {**_row(GAP, name, None, status=cap.status), "package_name": cap.detail or _WHY.get(cap.status)}
            for name, cap in self.capabilities.items() if cap.status not in (OK, EMPTY)
        ]
        apps, total = self.rows, len(self.rows)
        cut = limit is not None and len(gaps) + total > limit
        if cut:
            apps = apps[:max(limit - len(gaps) - 1, 0)]
            fits = total + len(gaps)
            gaps.insert(0, {
                **_row(GAP, ROW_LIMIT, None, status=TRUNCATED),
                "package_name": (f"{len(apps)} of {total} apps returned: the row limit left the rest out. "
                                 f"Query again with limit {fits} or more to get them all."),
            })
        coverage = COMPLETE if self.complete and not cut else PARTIAL
        rows = [{**row, "coverage": coverage, "total_apps": total} for row in gaps + apps]
        return rows if limit is None else rows[:limit]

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


def _named_apps(items, id_keys=("id",)) -> Optional[Tuple[Dict[int, Optional[str]], int]]:
    """`[{id, name}, ...]` as `({id: name}, unusable)`, first entry per ID.
    None when `items` is not a list. An entry without a usable ID cannot be a
    row (the ID is all a row is good for) but it is counted: a list that
    held apps we could not read is not an empty list."""
    if not isinstance(items, list):
        return None
    out: Dict[int, Optional[str]] = {}
    unusable = 0
    for item in items:
        app_id = None
        if isinstance(item, dict):
            app_id = next((i for i in (_positive_int(item.get(k)) for k in id_keys) if i), None)
        if app_id is None:
            unusable += 1
        elif app_id not in out:
            out[app_id] = _text(item.get("name"))
    return out, unusable


def _children_by_parent(items) -> Optional[Tuple[Dict[int, Dict[int, dict]], int]]:
    """`[{applicationId, children: [{mobileAppId, platform, name}]}]` as
    `({parent_id: {mobile_app_id: child}}, unusable)`. Repeated parents are
    merged and a repeated child is kept once, so nothing is ever counted
    twice. `unusable` counts containers and children that had no usable ID,
    and child lists that were not lists."""
    if not isinstance(items, list):
        return None
    out: Dict[int, Dict[int, dict]] = {}
    unusable = 0
    for item in items:
        parent = _positive_int(item.get("applicationId")) if isinstance(item, dict) else None
        if parent is None:
            unusable += 1
            continue
        children = out.setdefault(parent, {})
        raw = item.get("children")
        if raw is None:
            continue
        if not isinstance(raw, list):
            unusable += 1
            continue
        for child in raw:
            child_id = _positive_int(child.get("mobileAppId")) if isinstance(child, dict) else None
            if child_id is None:
                unusable += 1
            elif child_id not in children:
                children[child_id] = {"platform": _text(child.get("platform")), "package_name": _text(child.get("name"))}
    return out, unusable


def _read(parsed, count, source) -> Tuple[Optional[dict], Capability]:
    """A parsed collection as (items, capability). A list is only `ok` or
    `empty` when every entry in it was usable; otherwise the usable ones are
    kept and the part is `partial`, or `malformed` when none were."""
    if parsed is None:
        return None, Capability(MALFORMED, 0, source, _WHY[MALFORMED])
    items, unusable = parsed
    n = count(items)
    if not unusable:
        return items, Capability(OK if n else EMPTY, n, source)
    detail = f"{unusable} entr{'y' if unusable == 1 else 'ies'} had no usable ID and could not be listed"
    if not n:
        return None, Capability(MALFORMED, 0, source, detail)
    return items, Capability(PARTIAL, n, source, detail)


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
    if status == OK and not isinstance(payload, dict):
        status = MALFORMED
    if status == OK:
        # Each collection is judged on its own: a missing key is not an
        # empty list, and one readable collection does not vouch for the other.
        browser, caps["browser_applications"] = _read(
            _named_apps(payload.get("eumWebApplications")), len, "all_types")
        containers, caps["mobile_containers"] = _read(
            _named_apps(payload.get("mobileAppContainers")), len, "all_types")
    else:
        caps["browser_applications"] = Capability(status, 0, "all_types", _WHY.get(status, ""))
        caps["mobile_containers"] = Capability(status, 0, "all_types", _WHY.get(status, ""))

    if browser is None:
        # The Browser-only route is a compatibility fallback. It lists apps
        # by activity in a time range, so it can only ever be "partial". When
        # it does not work either, the main route's failure stays reported.
        fb_status, fb_payload = fetch(BROWSER_FALLBACK_PATH, {"time-range": TIME_RANGE})
        parsed = _named_apps(fb_payload, id_keys=("id", "applicationId")) if fb_status == OK else None
        if parsed is not None and (parsed[0] or not parsed[1]):
            browser = parsed[0]
            caps["browser_applications"] = Capability(
                PARTIAL, len(browser), "browser_fallback",
                "Fallback route: lists apps active in the last hour only; apps without traffic are missing.",
            )

    for app_id, name in (browser or {}).items():
        rows.append(_row("browser", name, app_id))

    m_status, m_payload = fetch(MOBILE_PATH, {"time-range": TIME_RANGE})
    if m_status == OK:
        children, caps["mobile_children"] = _read(
            _children_by_parent(m_payload), lambda c: sum(len(k) for k in c.values()), "mobile")
        m_status = caps["mobile_children"].status
    else:
        children = None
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
