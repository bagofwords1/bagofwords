// /composables/useMyFetch.ts

// Concurrent identical GETs share one network call. Different components
// routinely request the same endpoint within milliseconds of each other on
// page load (measured: organization/members twice at a 0ms gap, review-hunks
// twice 97ms apart, whoami/settings/llm-models each twice during report boot)
// and every duplicate response triggered its own state update and re-render —
// the visible "flicker" while a page settles. In-flight-only, never a TTL
// cache: once a response lands the entry is gone, so nothing is ever served
// stale. Each caller gets its own clone of the body so one component mutating
// its copy (sorting in place, etc.) cannot alias another's. A caller that
// passes `noClone: true` takes the body as it came, and must never write into
// it: a shared dashboard's data (one request per page, too large to copy).
const inflightGets = new Map<string, Promise<any>>()

// The key of a GET that may share an in-flight call. It holds the
// Authorization the call sends: another sender (an embedded artifact's next
// viewer) must not receive this one's answer. In memory only, like the call.
export const inflightGetKey = (authorization: string, organizationId: string, request: string, query: unknown) =>
  JSON.stringify([authorization, organizationId, request, query ?? null])

const cloneBody = (data: any) => {
  try { return structuredClone(data) } catch { return data }
}

export const useMyFetch: typeof useFetch = async (request, opts?) => {
  const config = useRuntimeConfig()
  const { token } = useAuth()
  const { ensureOrganization } = useOrganization()
  // An embedded artifact acts as the host application's user (useEmbedCredential).
  const embed = useEmbedCredential().value

  const isClient = process.client
  // A stream is not a $fetch, so it tells the session guard itself
  // (plugins/00.session-guard.client.ts). Read before the first await.
  const reportRefused = (opts as any)?.stream ? useNuxtApp().$reportRefused : null

  // Ensure organization is loaded before making the request
  const orgResult = embed ? { id: embed.organizationId } : await ensureOrganization()

  // Ours, not $fetch's: never sent on.
  const { noClone, ...fetchOpts } = (opts || {}) as any
  opts = fetchOpts
  opts.headers = {
    ...opts.headers,
    Authorization: embed ? `Bearer ${embed.token}` : `${token.value}`,
  }

  // Add the organization ID to the headers if it's set
  // Use the returned organization from ensureOrganization to avoid timing issues
  if (orgResult?.id) {
    opts.headers['X-Organization-Id'] = orgResult.id
  } else {
    // Still make the request but without org header - let backend handle the error
    console.warn('No organization ID available for API request:', request)
  }

  if (opts.stream) {
    // passStatuses: non-OK statuses the caller reads itself (e.g. 429, a
    // refused prompt whose JSON body says why) instead of a rejection.
    const { stream: _, passStatuses, headers: rawHeaders, ...fetchOpts } = opts as any
    const headers = { ...(rawHeaders as Record<string, string>), 'Accept': 'text/event-stream', 'Cache-Control': 'no-cache' }
    return new Promise((resolve, reject) => {
      fetch(`${config.public.baseURL}${request}`, {
        ...fetchOpts,
        headers,
      }).then(async (response) => {
        if (response.status === 401) {
          await reportRefused?.({ status: 401, authorization: headers.Authorization })
        }
        if (!response.ok && !(passStatuses || []).includes(response.status)) {
          reject(new Error(`HTTP error! status: ${response.status}`))
        } else {
          resolve({ data: response })
        }
      }).catch(reject)
    })
  }

  // This app is a client-side SPA. On the client, prefer $fetch so calls made
  // from onMounted/watch/event handlers do not register new async-data entries
  // during route transitions.
  if (isClient) {
    try {
      const method = String((opts as any).method || 'GET').toUpperCase()
      // A request that can be aborted (a stoppable run) never shares its
      // call: aborting it would abort every caller waiting on the same one.
      const canDedupe =
        method === 'GET' && typeof request === 'string' && !(opts as any).body && !(opts as any).signal
      let data: any
      if (canDedupe) {
        // Older tabs need the server to include the component script in page HTML.
        const path = request.split('?')[0].replace(/^\/api\//, '/')
        if (/^\/artifacts\/(?:[^/]+|report\/[^/]+\/latest)$/.test(path) ||
            /^\/r\/[^/]+\/artifacts\/[^/]+$/.test(path) ||
            /^\/d\/[^/]+\/(?:draft\/)?content$/.test(path)) {
          opts.headers['X-Artifact-UI'] = '1'
        }
        const key = inflightGetKey(opts.headers.Authorization, orgResult?.id || '', request,
          (opts as any).query ?? (opts as any).params)
        let inflight = inflightGets.get(key)
        if (!inflight) {
          inflight = $fetch(request, { baseURL: config.public.baseURL, ...opts })
            .finally(() => { inflightGets.delete(key) })
          inflightGets.set(key, inflight)
        }
        data = noClone ? await inflight : cloneBody(await inflight)
      } else {
        data = await $fetch(request, {
          baseURL: config.public.baseURL,
          ...opts
        })
      }
      return {
        data: ref(data),
        error: ref(null),
        pending: ref(false),
        refresh: () => {},
        status: ref('success')
      }
    } catch (error) {
      // The workspace was taken away while this tab was open (the session in
      // memory still says member): go to the app launcher, reloading so the
      // session is read again. Never from a page an app user may be on.
      if (!embed && (error as any)?.data?.error_code === 'workspace.access_required'
          && typeof window !== 'undefined' && !isAppUserPath(window.location.pathname)) {
        window.location.assign('/apps')
      }
      return {
        data: ref(null),
        error: ref(error),
        pending: ref(false),
        refresh: () => {},
        status: ref('error')
      }
    }
  }

  return useFetch(request, { baseURL: config.public.baseURL, ...opts })
    .then(response => {
      return response
    })
    .catch(error => {
      throw error
    });
};
