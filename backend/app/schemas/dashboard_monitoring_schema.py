from typing import Literal, Optional

from pydantic import BaseModel

from app.schemas.base import UTCDatetime

DashboardReach = Literal["all", "shared", "public"]
DashboardSort = Literal["views", "last_viewed", "created", "title"]


class DashboardMonitoringTotals(BaseModel):
    created: int             # every dashboard, drafts included
    created_in_period: int
    drafts: int              # of `created`, the ones with nothing published
    published: int
    shared: int              # published, and someone besides the owner can open it
    public: int              # of `shared`, open to anyone with the link
    views: int               # in the period, of the published ones


class SharedWith(BaseModel):
    """Who a published dashboard reaches, by its widest audience."""
    kind: Literal["public", "organization", "people", "folder", "project", "none"]
    name: Optional[str] = None   # the folder, the project, or the only group
    users: int = 0
    groups: int = 0


class DashboardAgent(BaseModel):
    id: str
    name: str
    type: Optional[str] = None
    icon_token: Optional[str] = None


# partial: some of its queries were recorded; not_recorded: none was.
SourcesStatus = Literal["recorded", "partial", "not_recorded"]


class SourcesSummary(BaseModel):
    """How many tables and files a published dashboard reads."""
    status: SourcesStatus
    tables: int
    files: int


class MonitoredDashboard(BaseModel):
    id: str
    title: Optional[str] = None
    mode: str
    owner_name: Optional[str] = None
    owner_email: Optional[str] = None
    created_at: UTCDatetime
    shared_with: SharedWith
    views: int
    last_viewed_at: Optional[UTCDatetime] = None
    agents: list[DashboardAgent]
    sources: SourcesSummary


class DashboardMonitoringPage(BaseModel):
    totals: DashboardMonitoringTotals
    items: list[MonitoredDashboard]
    total_items: int             # rows matching the filter, across all pages


class DashboardViewer(BaseModel):
    id: str
    name: Optional[str] = None
    email: Optional[str] = None
    visits: int                  # a running total, one per ten minutes at most
    last_visited_at: UTCDatetime


class DashboardViewersPage(BaseModel):
    items: list[DashboardViewer]
    total_items: int


class DashboardSource(BaseModel):
    """A table or a file published dashboards read."""
    key: str                     # what GET /console/dashboards?source= takes
    kind: Literal["table", "file"]
    name: str                    # "" for a file deleted since
    connection_name: Optional[str] = None
    connection_type: Optional[str] = None
    origin: Optional[str] = None  # a file's: upload, connector or artifact
    available: bool              # still in the agent's catalog, or still stored
    dashboards: int              # how many published dashboards read it


class DashboardSourcesPage(BaseModel):
    items: list[DashboardSource]
    total_items: int


class QuerySource(DashboardSource):
    columns: list[str]
    certain: bool                # false: a file the query was given and may read


class DashboardQuery(BaseModel):
    id: str
    title: str
    # Why what it reads is not (all) known; null when it is.
    reason: Optional[Literal["slides", "per_viewer", "failed", "viewer_input", "saved_query", "older"]] = None
    agents: list[str]            # the names of the agents its tables belong to
    sources: list[QuerySource]
    saved_queries: list[str]     # the saved queries it reads, by title
    statements: list[str]        # what it ran at the last publish


class DashboardLineage(BaseModel):
    """What one published dashboard reads, query by query."""
    id: str
    published_at: Optional[UTCDatetime] = None
    published_by: Optional[str] = None
    agents: list[DashboardAgent]
    status: SourcesStatus
    queries: list[DashboardQuery]
