/** What GET /console/dashboards and its /sources answer with. */
export interface DashboardAgent { id: string; name: string; type?: string | null; icon_token?: string | null }

export type SourcesStatus = 'recorded' | 'partial' | 'not_recorded'

export interface MonitoredDashboard {
    id: string
    title?: string | null
    mode: string
    owner_name?: string | null
    owner_email?: string | null
    created_at: string
    shared_with: { kind: 'public' | 'organization' | 'people' | 'folder' | 'project' | 'none'; name?: string | null; users: number; groups: number }
    views: number
    last_viewed_at?: string | null
    agents: DashboardAgent[]
    sources: { status: SourcesStatus; tables: number; files: number }
}

export interface DashboardSource {
    key: string
    kind: 'table' | 'file'
    name: string
    connection_name?: string | null
    connection_type?: string | null
    origin?: string | null
    available: boolean
    dashboards: number
}

export type UnknownReason = 'slides' | 'per_viewer' | 'failed' | 'viewer_input' | 'saved_query' | 'older'

export interface DashboardQuery {
    id: string
    title: string
    reason?: UnknownReason | null
    agents: string[]
    sources: (DashboardSource & { columns: string[]; certain: boolean })[]
    saved_queries: string[]
    statements: string[]
}

export interface DashboardLineage {
    id: string
    published_at?: string | null
    published_by?: string | null
    agents: DashboardAgent[]
    status: SourcesStatus
    queries: DashboardQuery[]
}

export interface DashboardAnalytics {
    views: number
    signedInViews: number
    authenticatedViewers: number
    daily: { date: string; views: number }[]
    surfaces: Record<string, number>
}

export interface ViewBucket { from: string; to: string; views: number }

const DAY = 86_400_000

/**
 * One bar per UTC day of the period, days without a view included, or one per
 * week when there would be too many bars to tell apart. The weeks end on the
 * last day, so only the first can be a short one. Without a start (all time)
 * the first viewed day is the start.
 */
export function viewBuckets(daily: { date: string; views: number }[], start: string, end: string, maxDays = 92): ViewBucket[] {
    if (!daily.length) return []
    const byDay = new Map(daily.map(d => [d.date, d.views]))
    const first = Date.parse(start || daily.map(d => d.date).sort()[0]!)
    const last = Date.parse(end)
    const size = (last - first) / DAY + 1 > maxDays ? 7 : 1
    const buckets: ViewBucket[] = []
    for (let to = last; to >= first; to -= size * DAY) {
        const from = Math.max(first, to - (size - 1) * DAY)
        let views = 0
        for (let day = from; day <= to; day += DAY) views += byDay.get(new Date(day).toISOString().slice(0, 10)) || 0
        buckets.unshift({ from: new Date(from).toISOString().slice(0, 10), to: new Date(to).toISOString().slice(0, 10), views })
    }
    return buckets
}
