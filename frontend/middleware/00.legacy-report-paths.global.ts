import { legacyReportPathTarget } from '~/utils/legacyReportPaths'

// Send a legacy /reports/... page link to the same page under /sessions, with
// the query and hash intact (see utils/legacyReportPaths.ts for why).
//
// Named 00.* so it runs before the auth, onboarding and permission
// middleware, which would otherwise judge a path that no longer has a page.
export default defineNuxtRouteMiddleware((to) => {
  const target = legacyReportPathTarget(to.path)
  if (target === null) return
  return navigateTo({ path: target, query: to.query, hash: to.hash }, { replace: true, redirectCode: 301 })
})
