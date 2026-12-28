// /composables/useApiKeyPolicy.ts
//
// What the current organization lets a member do with personal API keys
// (GET /api/api_keys/policy, readable by any member). Org setting
// `allow_user_api_keys` off: no new keys can be created and the ones that
// exist stop working until it is turned back on; MCP sign-in with OAuth is
// unaffected. Fetched fresh each time a panel opens (not cached with the org
// settings) so a member sees an admin's change without reloading.

type ApiKeyPolicy = {
  personal_keys_allowed: boolean
  mcp_enabled: boolean
  // Org setting api_key_max_lifetime_days; null = a key may never expire.
  max_lifetime_days?: number | null
}

export const useApiKeyPolicy = () => {
  // Optimistic default: an older backend without the endpoint keeps today's UI.
  const personalKeysAllowed = ref(true)
  // Longest a new key may live, in days; null = no limit.
  const maxLifetimeDays = ref<number | null>(null)

  const loadPolicy = async () => {
    try {
      const res = await useMyFetch('/api/api_keys/policy')
      const data = res.data?.value as ApiKeyPolicy | null
      if (res.status.value === 'success' && data) {
        personalKeysAllowed.value = data.personal_keys_allowed !== false
        maxLifetimeDays.value = data.max_lifetime_days || null
      }
    } catch {
      // non-fatal: keep the default
    }
  }

  return { personalKeysAllowed, maxLifetimeDays, loadPolicy }
}
