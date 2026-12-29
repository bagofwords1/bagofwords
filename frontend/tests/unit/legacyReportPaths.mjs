// Old /reports page links must land on the same page under /sessions.
import assert from 'node:assert/strict'
import { legacyReportPathTarget } from '../../utils/legacyReportPaths.ts'

assert.equal(legacyReportPathTarget('/reports'), '/sessions')
assert.equal(legacyReportPathTarget('/reports/'), '/sessions')
assert.equal(legacyReportPathTarget('/reports/new'), '/sessions/new')
assert.equal(legacyReportPathTarget('/reports/abc-123'), '/sessions/abc-123')
assert.equal(legacyReportPathTarget('/reports/abc/extra/deep'), '/sessions/abc/extra/deep')

// Not legacy page paths: left alone.
for (const path of ['/', '/sessions', '/sessions/abc', '/reportsx', '/reports-archive/1', '/r/abc', '/api/reports/abc', '/projects/reports', '/dashboards']) {
  assert.equal(legacyReportPathTarget(path), null, path)
}
console.log('PASS: legacy /reports page paths map to /sessions; other paths are untouched')
