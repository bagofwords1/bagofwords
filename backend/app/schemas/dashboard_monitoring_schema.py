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
