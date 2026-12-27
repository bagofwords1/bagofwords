// /composables/useOrgSettings.ts

type Feature = {
  name: string
  description: string
  is_lab?: boolean
  editable?: boolean
  state?: 'enabled' | 'disabled' | 'locked'
  value?: boolean | number | string | null
}

type OrganizationSettingsResponse = {
  id: string
  organization_id: string
  created_at: string
  updated_at: string
  config: {
    general?: Record<string, any>
    ai_features?: Record<string, Feature>
    allow_llm_see_data?: Feature
    allow_file_upload?: Feature
    enable_llm_judgement?: Feature
    [key: string]: any
  }
}

export const useOrgSettings = () => {
  const { organization, ensureOrganization } = useOrganization()

  // Cache settings per organization id
  const key = computed(() => `org-settings-${organization.value?.id || 'none'}`)
  const settings = useState<OrganizationSettingsResponse | null>(key.value, () => null)
  const loading = useState<boolean>(`${key.value}-loading`, () => false)
  const error = useState<string | null>(`${key.value}-error`, () => null)

  const fetchSettings = async () => {
    // Dedupe: ~19 components call useOrgSettings(), each with an immediate
    // watcher. Without this guard every one fires its own
    // GET /api/organization/settings on page load (a request storm). Skip if
    // already cached or in-flight; the shared useState cache means all callers
    // still receive the result.
    if (loading.value || settings.value) return
    error.value = null
    loading.value = true
    try {
      await ensureOrganization()
      const res = await useMyFetch('/api/organization/settings')
      if (res.status.value !== 'success') {
        const msg = (res.error?.value as any)?.data?.message || 'Failed to fetch organization settings'
        throw new Error(msg)
      }
      settings.value = res.data.value as OrganizationSettingsResponse
    } catch (e: any) {
      error.value = e.message || 'Failed to fetch organization settings'
    } finally {
      loading.value = false
    }
  }

  // Auto-fetch when org id becomes available
  watch(
    () => organization.value?.id,
    async (newId, oldId) => {
      if (newId && newId !== oldId) {
        await fetchSettings()
      }
    },
    { immediate: true }
  )

  const getFeature = (path: string): Feature | undefined => {
    const cfg = settings.value?.config
    if (!cfg) return undefined
    // direct key first
    if (cfg[path]) return cfg[path] as Feature
    // ai_features map fallback
    const ai = cfg.ai_features || {}
    return ai[path]
  }

  const featureEnabled = (feature?: Feature) => {
    if (!feature) return false
    if (feature.state && feature.state !== 'enabled') return false
    if (typeof feature.value === 'boolean') return feature.value === true
    return feature.state === 'enabled'
  }

  const isJudgeEnabled = computed(() => featureEnabled(getFeature('enable_llm_judgement')))
  const canUploadFiles = computed(() => featureEnabled(getFeature('enable_file_upload')))
  const isMcpEnabled = computed(() => featureEnabled(getFeature('mcp_enabled')))
  const isMcpToolsEnabled = computed(() => featureEnabled(getFeature('enable_mcp_tools')))
  const allowLlmSeeData = computed(() => featureEnabled(getFeature('allow_llm_see_data')))
  const { hasFeature } = useEnterprise()
  const isModelTrainingEnabled = computed(() => hasFeature('model_training') && getFeature('model_training')?.value === true)
  const isTrainingModeEnabled = computed(() => featureEnabled(getFeature('enable_training_mode')))
  const isDemoDataEnabled = computed(() => isTrainingModeEnabled.value && featureEnabled(getFeature('enable_demo_data_generation')))
  const isFollowUpsEnabled = computed(() => featureEnabled(getFeature('enable_follow_ups')))
  const isCustomQueriesEnabled = computed(() => featureEnabled(getFeature('enable_custom_queries')))
  const isAgentDreamingEnabled = computed(() => featureEnabled(getFeature('enable_agent_dreaming')))
  // Off by default (matches the backend schema): the mic button shows only
  // once an admin turns the feature on in AI settings.
  const isVoiceInputEnabled = computed(() => featureEnabled(getFeature('enable_voice_input')))
  // Defaults on: an org whose stored settings predate the flag still has memory.
  const isUserMemoryEnabled = computed(() => {
    const f = getFeature('enable_user_memory')
    return f ? featureEnabled(f) : true
  })

  return {
    settings,
    loading,
    error,
    fetchSettings,
    // flags
    isJudgeEnabled,
    canUploadFiles,
    isMcpEnabled,
    isMcpToolsEnabled,
    allowLlmSeeData,
    isWorldEnabled: computed(() => !!organization.value?.id && settings.value?.organization_id === organization.value.id && featureEnabled(getFeature('show_world'))),
    isTrainingModeEnabled,
    isModelTrainingEnabled,
    isDemoDataEnabled,
    isFollowUpsEnabled,
    isCustomQueriesEnabled,
    isUserMemoryEnabled,
    isAgentDreamingEnabled,
    isVoiceInputEnabled,
    // raw accessor
    getFeature,
  }
}


