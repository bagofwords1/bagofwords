// The session pages lived under /reports until they were renamed to
// /sessions. Old links are in sent emails, Slack/Teams messages, MCP
// responses, transcripts and bookmarks, so they must keep working forever.
// Returns the /sessions path for a legacy /reports page path, or null when
// the path is not one. Only pages: the API keeps its /api/reports routes.
export function legacyReportPathTarget(path: string): string | null {
  if (path === '/reports' || path === '/reports/') return '/sessions'
  if (path.startsWith('/reports/')) return '/sessions/' + path.slice('/reports/'.length)
  return null
}
