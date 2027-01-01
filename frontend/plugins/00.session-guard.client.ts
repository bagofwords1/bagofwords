import { createSessionGuard } from '~/utils/sessionGuard'

// Leaves for the sign-in page when the session ends while a page is open,
// instead of letting every list fail and render as an empty organization.
// Covers every $fetch (useMyFetch, direct callers, nuxt-auth's session check);
// a caller using the browser's own fetch reports through $reportRefused.
export default defineNuxtPlugin({
  name: 'session-guard',
  enforce: 'pre',
  setup() {
    const { token } = useAuthState()
    const router = useRouter()
    const config = useRuntimeConfig()
    const cookieName = (config.public as any)?.auth?.provider?.token?.cookieName || 'auth.token'
    const whoamiPath = `${config.public.baseURL}/users/whoami`

    const onRefused = createSessionGuard({
      currentAuthorization: () => token.value || null,
      cookieAuthorization: () => {
        const entry = document.cookie.split('; ').find(c => c.startsWith(`${cookieName}=`))
        const value = entry && decodeURIComponent(entry.slice(cookieName.length + 1))
        return value ? `Bearer ${value}` : null
      },
      // No matched route yet: the app is loading and the auth middleware decides.
      isProtectedPage: () => {
        const route = router.currentRoute.value
        const auth = route.meta.auth as any
        return route.matched.length > 0 && auth !== false && !auth?.unauthenticatedOnly
      },
      checkSession: async (authorization) => {
        const response = await fetch(whoamiPath, {
          headers: { Authorization: authorization }, signal: AbortSignal.timeout(10000),
        })
        const body = response.ok ? await response.json() : null
        return { status: response.status, organizationIds: body?.organizations?.map((o: any) => o.id) }
      },
      // Full page loads: nothing of the ended session stays in memory.
      goToSignIn: () => {
        const query = new URLSearchParams({ session: 'ended', redirect: router.currentRoute.value.fullPath })
        window.location.assign(`/users/sign-in?${query}`)
      },
      goHome: () => window.location.assign('/'),
      reload: () => window.location.reload(),
    })

    globalThis.$fetch = $fetch.create({
      onResponseError: ({ request, response, options }) => {
        const url = typeof request === 'string' ? request : request.url
        return onRefused({
          status: response.status,
          authorization: options.headers.get('Authorization') || '',
          organizationId: options.headers.get('X-Organization-Id') || undefined,
          detail: response._data?.detail,
          isSessionCheck: url.split('?')[0].endsWith('/users/whoami'),
        })
      },
    }) as typeof $fetch

    return { provide: { reportRefused: onRefused } }
  },
})
