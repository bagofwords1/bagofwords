import assert from 'node:assert/strict'

import { viewBuckets } from '../../utils/monitoredDashboard.ts'

// The daily counters only have the days somebody opened the dashboard. The
// chart shows the days nobody did too, and never drops a view.
const total = buckets => buckets.reduce((sum, b) => sum + b.views, 0)

const month = viewBuckets([{ date: '2026-12-05', views: 3 }, { date: '2026-12-31', views: 2 }], '2026-12-02', '2026-12-31')
assert.equal(month.length, 30, 'one bar per day, both ends included')
assert.deepEqual(month[0], { from: '2026-12-02', to: '2026-12-02', views: 0 })
assert.equal(month[3].views, 3)
assert.equal(month.at(-1).views, 2)

const quarter = viewBuckets([{ date: '2026-10-03', views: 1 }], '2026-10-03', '2026-12-31')
assert.equal(quarter.length, 90, 'a 90-day period is still shown day by day')

// All time: from the first viewed day, by week, the last week ending today.
const daily = [{ date: '2026-01-01', views: 4 }, { date: '2026-06-15', views: 5 }, { date: '2026-12-31', views: 6 }]
const ever = viewBuckets(daily, '', '2026-12-31')
assert.equal(ever[0].from, '2026-01-01')
assert.equal(ever.at(-1).to, '2026-12-31')
assert.equal(total(ever), 15, 'every view is in exactly one week')
assert.ok(ever.slice(1).every(b => (Date.parse(b.to) - Date.parse(b.from)) / 86_400_000 === 6))
ever.slice(1).forEach((b, i) => assert.equal(Date.parse(b.from) - Date.parse(ever[i].to), 86_400_000, 'no gap, no overlap'))

assert.deepEqual(viewBuckets([], '', '2026-12-31'), [])
console.log('monitoredDashboardViews: ok')
