// What to do when the API refuses a request of a signed-in page: the session
// may have ended (removed member, sign-out in another tab, expiry), or only
// this request was refused (a data source rejecting its own credentials also
// answers 401). The session check decides; plugins/00.session-guard.client.ts
// wires this to the app.

// backend/app/core/permission_resolver.py, assert_principal_belongs_to_org.
const NOT_A_MEMBER = 'User is not a member of this organization'

export interface RefusedRequest {
  status: number
  // What the request was sent with; '' for an anonymous one.
  authorization: string
  organizationId?: string
  detail?: unknown
  // The refused request was itself the session check (GET /users/whoami).
  isSessionCheck?: boolean
}

export interface SessionGuardDeps {
  // The Authorization this tab sends, null once it is signed out.
  currentAuthorization: () => string | null
  // The Authorization of the browser's session cookie, which another tab may
  // have replaced since this one was loaded.
  cookieAuthorization: () => string | null
  // Whether the page being shown needs a session at all.
  isProtectedPage: () => boolean
  checkSession: (authorization: string) => Promise<{ status: number, organizationIds?: string[] }>
  goToSignIn: () => void
  goHome: () => void
  reload: () => void
  // How long callers wait while the browser leaves the page.
  leaveMs?: number
}

export function createSessionGuard(deps: SessionGuardDeps) {
  let leaving: Promise<void> | null = null
  let checking: Promise<{ status: number, organizationIds?: string[] } | null> | null = null

  // One departure however many requests fail together. Callers wait on it, so
  // the page does not show "nothing here yet" on its way out. It ends by
  // itself in case the person chose to stay (an "unsaved changes" prompt).
  function leave(go: () => void): Promise<void> {
    if (!leaving) {
      leaving = new Promise<void>(resolve => setTimeout(resolve, deps.leaveMs ?? 10000))
        .then(() => { leaving = null })
      go()
    }
    return leaving
  }

  function sessionEnded(authorization: string): Promise<void> {
    const cookie = deps.cookieAuthorization()
    // Someone signed in from another tab: that session is good, load it.
    const replaced = !!cookie && cookie !== authorization
    return leave(replaced ? deps.reload : deps.goToSignIn)
  }

  /** Resolves when the caller may go on to handle its error. */
  return async function onRefused(request: RefusedRequest): Promise<void> {
    const { status, authorization, organizationId } = request
    const removed = status === 403 && request.detail === NOT_A_MEMBER && !!organizationId
    if (status !== 401 && !removed) return
    // Not this tab's session: an embed's credential, or a request that was
    // still on its way when the person signed out.
    if (!authorization || authorization !== deps.currentAuthorization()) return
    if (!deps.isProtectedPage()) return
    if (leaving) return leaving
    if (request.isSessionCheck) return sessionEnded(authorization)

    checking ??= deps.checkSession(authorization).catch(() => null).finally(() => { checking = null })
    const session = await checking
    if (session?.status === 401) return sessionEnded(authorization)
    // Still signed in, but no longer in the organization this tab works in.
    if (removed && session?.organizationIds && !session.organizationIds.includes(organizationId!)) {
      return leave(deps.goHome)
    }
  }
}
