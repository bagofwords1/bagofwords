"""bow.artifacts: the published dashboards, as Monitoring > Dashboards lists
them (dashboard_monitoring.dashboards_page), for the BOW source. Metadata
only: no dashboard content and no viewer names. Full admins only, like the tab.
"""
from datetime import timedelta

import pandas as pd

from app.schemas.bow_source_schema import MAX_GROUPS, MAX_ROWS, BowQuery

COLUMNS = {
    "artifact_id": "string", "title": "string", "type": "string", "owner_name": "string", "owner_email": "string",
    "created_at": "datetime", "reach": "string", "shared_with_name": "string", "shared_users": "number",
    "shared_groups": "number", "views": "number", "last_viewed_at": "datetime",
}
DEFAULT_COLUMNS = ["title", "owner_name", "created_at", "reach", "views", "last_viewed_at"]
DESCRIPTION = '''One row per published dashboard (artifact), organization admins only: who owns it, who can open it, its views.
Use ds_clients["bow"].execute_query({"dataset":"artifacts", "time_range":{"relative":"30d"}}). Never SQL.
reach is the widest audience: public (anyone with the link) | organization | people | folder | project | none (owner only).
shared_with_name names the folder, project or only group; shared_users / shared_groups count direct shares (reach = people).
time_range (default 30d, maximum 366d, whole UTC days) bounds views ONLY: every published dashboard is returned, and
created_at / last_viewed_at are never bounded by it. For "created last week" or "never opened", filter those columns in code.
query is plain text matched against the title and the owner; it is not the Diagnosis grammar.
columns, group_by, metrics, sort and limit work as in the other datasets, e.g.
{"dataset":"artifacts","group_by":["reach"],"metrics":[{"op":"count","name":"dashboards"}]}.
Drafts are not listed; a printed note says how many there are. Who viewed a dashboard is not here: its Analytics shows it.
State the time window when you report views.'''


async def may_read(db, organization, user) -> bool:
    from app.core.permission_resolver import FULL_ADMIN, resolve_permissions
    rights = await resolve_permissions(db, str(user.id), str(organization.id))
    return rights.has_org_permission(FULL_ADMIN)


def _check(q: BowQuery) -> list[str]:
    """The result's column names, or what is wrong with the request."""
    requested = q.group_by if q.metrics else (q.columns or DEFAULT_COLUMNS)
    unknown = (set(requested) | {m.field for m in q.metrics if m.op != "count"}) - set(COLUMNS)
    if unknown:
        raise ValueError(f"Unknown artifacts columns: {', '.join(sorted(map(str, unknown)))}. "
                         f"Available: {', '.join(COLUMNS)}")
    names = list(requested) + [m.name for m in q.metrics]
    if len(set(names)) != len(names):
        raise ValueError("Column and metric names must be unique")
    for m in q.metrics:
        if m.op == "count" and m.field is not None:
            raise ValueError("count counts rows; use count_distinct for a field")
        if m.op in ("sum", "avg") and COLUMNS[m.field] != "number":
            raise ValueError("sum/avg require a numeric field")
    if any(s.field not in names for s in q.sort):
        raise ValueError("Sort fields must be included in the result")
    cap = MAX_GROUPS if q.metrics else MAX_ROWS
    if q.limit and q.limit > cap:
        raise ValueError(f"Maximum result size is {cap}")
    return names


def _aggregate(df, q: BowQuery):
    def one(group):
        return [len(group) if m.op == "count" else int(group[m.field].nunique()) if m.op == "count_distinct"
                else group[m.field].sum() if m.op == "sum" else group[m.field].mean() for m in q.metrics]

    names = q.group_by + [m.name for m in q.metrics]
    if not q.group_by:
        return pd.DataFrame([one(df)], columns=names)
    return pd.DataFrame([[*key, *one(group)] for key, group in df.groupby(q.group_by, dropna=False)], columns=names)


async def query_artifacts(db, organization, user, q: BowQuery, start, end):
    from app.services.dashboard_monitoring import dashboards_page

    if not await may_read(db, organization, user):
        raise PermissionError("bow.artifacts is for organization admins only")
    names = _check(q)
    # Whole days, as the tab counts them: "30d" is today and the 29 before it.
    if q.time_range.relative:
        start = min(start + timedelta(days=1), end)
    else:
        end -= timedelta(microseconds=1)
    page = await dashboards_page(db, user, organization, start=start, end=end, search=q.query, limit=MAX_ROWS + 1)
    if len(page["items"]) > MAX_ROWS:
        raise ValueError(f"Result exceeds {MAX_ROWS} dashboards; narrow it with query")
    df = pd.DataFrame([{
        **{k: item[k] for k in ("title", "owner_name", "owner_email", "created_at", "views", "last_viewed_at")},
        "artifact_id": item["id"], "type": item["mode"], "reach": item["shared_with"]["kind"],
        "shared_with_name": item["shared_with"].get("name"), "shared_users": item["shared_with"].get("users", 0),
        "shared_groups": item["shared_with"].get("groups", 0),
    } for item in page["items"]], columns=list(COLUMNS))
    for name, kind in COLUMNS.items():
        if kind == "number":
            df[name] = pd.to_numeric(df[name])
    if q.metrics:
        df = _aggregate(df, q)
        for m in q.metrics:
            df[m.name] = pd.to_numeric(df[m.name])
    if q.sort:
        df = df.sort_values([s.field for s in q.sort], ascending=[s.direction == "asc" for s in q.sort], kind="stable")
    if q.metrics and not q.limit and len(df) > MAX_GROUPS:
        raise ValueError(f"Result exceeds {MAX_GROUPS} rows; group by fewer columns or request an explicit limit")
    df = (df.head(q.limit) if q.limit else df)[names].reset_index(drop=True)

    # The readers of a saved result follow the source's usual rule for
    # organization-wide monitoring data (bow_source_access.can_read).
    df.attrs["bow_source"] = {"version": 1, "source_id": "builtin:bow", "organization_id": str(organization.id),
                              "report_ids": [], "scope_ids": None, "principal_id": str(user.id),
                              "request": q.model_dump(mode="json"), "start": start.isoformat() + "Z",
                              "end": end.isoformat() + "Z", "complete": True}
    notices = [f"Note: views are counted from {start:%Y-%m-%d} to {end:%Y-%m-%d} (UTC days)."]
    if page["totals"]["drafts"]:
        notices.append(f"{page['totals']['drafts']} dashboard(s) in the organization are unpublished drafts, not listed.")
    if not page["items"] and q.query.strip():
        notices.append("0 rows: query matches only the title or the owner. Filter other columns in code.")
    df.attrs["bow_notice"] = " ".join(notices)
    return df
