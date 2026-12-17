// Copy text to the clipboard on every install, HTTPS or not.
//
// navigator.clipboard exists only in a secure context (HTTPS or localhost).
// Self-hosted installs are often served over plain http on an internal host,
// where navigator.clipboard is undefined and every copy button used to throw.
// The legacy textarea + execCommand('copy') path still works there, and in an
// iframe whose host did not grant clipboard-write.
//
// copyText resolves when the text is on the clipboard and rejects when no path
// worked, so `await copyText(x)` is a drop-in for
// `await navigator.clipboard.writeText(x)`, try/catch included.

export async function copyText(text: string): Promise<void> {
  const value = text ?? ''
  const clip = typeof navigator !== 'undefined' ? navigator.clipboard : undefined
  if (clip?.writeText && (typeof window === 'undefined' || window.isSecureContext !== false)) {
    try {
      await clip.writeText(value)
      return
    } catch {
      // Denied (e.g. an iframe without clipboard-write): try the legacy path.
    }
  }
  if (!legacyCopy(value)) throw new Error('Clipboard unavailable')
}

// Same as copyText, for callers that only want to know whether it worked.
export async function tryCopyText(text: string): Promise<boolean> {
  try {
    await copyText(text)
    return true
  } catch {
    return false
  }
}

function legacyCopy(text: string): boolean {
  if (typeof document === 'undefined' || !document.body) return false
  const active = document.activeElement as HTMLElement | null
  // Inside a modal, the focus trap would pull focus back from a textarea on
  // <body>, so the selection would be lost: put it in the dialog instead.
  const host = (active?.closest?.('[role="dialog"]') as HTMLElement | null) || document.body
  const ta = document.createElement('textarea')
  ta.value = text
  ta.setAttribute('readonly', '')
  ta.setAttribute('aria-hidden', 'true')
  ta.style.position = 'fixed'
  ta.style.top = '0'
  ta.style.left = '0'
  ta.style.width = '1px'
  ta.style.height = '1px'
  ta.style.opacity = '0'
  ta.style.pointerEvents = 'none'
  host.appendChild(ta)
  let ok = false
  try {
    ta.focus({ preventScroll: true })
    ta.select()
    ta.setSelectionRange(0, text.length)
    ok = document.execCommand('copy')
  } catch {
    ok = false
  } finally {
    host.removeChild(ta)
    try { active?.focus?.({ preventScroll: true }) } catch { /* element gone */ }
  }
  return ok
}
