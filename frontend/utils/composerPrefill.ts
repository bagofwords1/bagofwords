// Text to type into a conversation's prompt box without sending it, handed
// from one page to the report page ("Fix with the agent" on a schema-change
// notification). It goes through sessionStorage, keyed by report id, and the
// URL only carries `?prefill=1`: the text names tables and columns, and a URL
// reaches the server on a reload and stays in the browser history.

const key = (reportId: string) => `bow.prefill:${reportId}`

export function setComposerPrefill(reportId: string, text: string): void {
  try {
    sessionStorage.setItem(key(reportId), text)
  } catch { /* storage unavailable: the box stays empty */ }
}

export function takeComposerPrefill(reportId: string): string | null {
  try {
    const text = sessionStorage.getItem(key(reportId))
    sessionStorage.removeItem(key(reportId))
    return text
  } catch {
    return null
  }
}
