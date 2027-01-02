<template>
  <div class="flex min-h-0 flex-col" data-testid="connection-about">
    <div class="flex shrink-0 items-center justify-between gap-3 px-5 pt-4 sm:px-6">
      <button
        type="button"
        class="-ms-1 inline-flex min-h-8 items-center gap-1 rounded-md px-1 text-sm text-ink-muted hover:text-ink"
        data-testid="connection-about-back"
        @click="$emit('back')"
      >
        <UIcon name="i-heroicons-chevron-left" class="h-4 w-4 rtl:rotate-180" />
        <span>{{ $t('data.aboutAllConnections') }}</span>
      </button>
      <button type="button" :aria-label="$t('common.close')" class="-me-1 flex h-8 w-8 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink" @click="$emit('close')">
        <UIcon name="i-heroicons-x-mark" class="h-5 w-5" />
      </button>
    </div>

    <div class="min-h-0 overflow-y-auto px-5 pb-6 pt-5 sm:px-10 sm:pb-8">
      <div class="flex flex-wrap items-center gap-x-4 gap-y-4">
        <div class="flex h-14 w-14 flex-none items-center justify-center rounded-xl border border-line bg-surface">
          <DataSourceIcon :type="entry.iconType" :connector-key="entry.connectorKey" class="h-8 max-w-8" />
        </div>
        <div class="min-w-0 flex-1 basis-48">
          <h3 class="break-words text-xl font-semibold leading-7 text-ink sm:text-2xl sm:leading-8">{{ entry.title }}</h3>
          <p class="mt-0.5 text-sm text-ink-muted">{{ tagline }}</p>
        </div>
        <UButton
          size="md"
          class="w-full justify-center sm:w-auto"
          data-testid="connection-about-connect"
          @click="$emit('connect')"
        >{{ $t('data.connect') }}</UButton>
      </div>

      <p v-if="entry.description" class="mt-6 text-sm leading-6 text-ink-2 sm:text-base sm:leading-7">{{ entry.description }}</p>

      <h4 class="mb-1 mt-7 text-base font-semibold text-ink">{{ $t('data.aboutInformation') }}</h4>
      <dl class="divide-y divide-line">
        <div v-for="row in rows" :key="row.key" class="about-row grid grid-cols-1 gap-x-4 gap-y-1 py-3 sm:grid-cols-[9.5rem_minmax(0,1fr)]" :data-testid="`about-row-${row.key}`">
          <dt class="text-sm text-ink-muted">{{ row.label }}</dt>
          <dd class="min-w-0 text-sm leading-6 text-ink">
            <span v-if="row.loading" class="bow-shimmer block h-4 w-40 max-w-full rounded" />
            <template v-else-if="row.key === 'tools' && toolNames.length">
              <ToolChips :names="toolNames" />
            </template>
            <template v-else>{{ row.value }}</template>
          </dd>
        </div>
      </dl>
    </div>
  </div>
</template>

<script setup lang="ts">
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import ToolChips from '~/components/connections/ToolChips.vue'
import { connectionHasFiles, connectionHasTables, connectionHasTools } from '~/composables/useConnectionCapabilities'

/**
 * What a connection is, shown before its form: the registry's own description,
 * what it gives an agent, how people sign in and what to have ready.
 *
 * Every row is derived from data the catalog already holds, so a connector
 * added to the registry gets this screen without writing anything for it.
 */
export interface AboutEntry {
  // The registry's form for this connector ('integration', 'data_source', …).
  uiForm?: string
  kind: 'ds' | 'preset' | 'custom_api_preset'
  type: string
  iconType: string
  connectorKey?: string | null
  title: string
  description?: string
  category?: string
  version?: string | null
  requiresLicense?: string | null
  sampleTools?: string[] | null
  setupGuide?: any[] | null
  // MCP / custom API presets: the sign-in methods the preset allows.
  allowedAuth?: string[] | null
  defaultAuth?: string | null
}

const props = defineProps<{
  entry: AboutEntry
  registry: Record<string, { data_shape?: string } | undefined>
}>()
defineEmits<{ (e: 'connect'): void; (e: 'back'): void; (e: 'close'): void }>()

const { t, te, locale } = useI18n()

// The form schema of a registry connector: its sign-in methods and required
// fields. Kept per type for the session so going back and forth is instant.
const fields = ref<any | null>(null)
const loadingFields = ref(false)
const needsFields = computed(() => props.entry.kind === 'ds')
async function loadFields() {
  fields.value = null
  if (!needsFields.value) return
  const cached = fieldsCache.get(props.entry.type)
  if (cached) { fields.value = cached; return }
  loadingFields.value = true
  const type = props.entry.type
  try {
    const res = await useMyFetch(`/data_sources/${type}/fields?auth_policy=system_only` as any, { method: 'GET' })
    const value = (res.data as any)?.value
    if (value) fieldsCache.set(type, value)
    if (props.entry.type === type) fields.value = value || null
  } finally {
    if (props.entry.type === type) loadingFields.value = false
  }
}
watch(() => `${props.entry.kind}:${props.entry.type}:${props.entry.connectorKey || ''}`, loadFields, { immediate: true })

const CATEGORY_LABELS: Record<string, string> = {
  databases: 'data.catDatabases', bi: 'data.catBi', infra: 'data.catInfra', services: 'data.catServices',
  dev: 'data.catDev', files: 'data.catFiles', custom: 'data.catCustom',
}
const isMcp = computed(() => props.entry.type === 'mcp')
const tagline = computed(() => {
  const parts: string[] = []
  const label = CATEGORY_LABELS[props.entry.category || '']
  if (label) parts.push(t(label))
  if (isMcp.value) parts.push(t('data.mcpBadge'))
  if (props.entry.version === 'beta') parts.push(t('data.aboutBeta'))
  return parts.join(' · ')
})

function listOf(items: string[], type: 'conjunction' | 'disjunction' = 'conjunction'): string {
  const clean = items.filter(Boolean)
  try {
    return new Intl.ListFormat(locale.value, { style: 'long', type }).format(clean)
  } catch {
    return clean.join(', ')
  }
}

const capabilityConn = computed(() => ({ type: props.entry.type }))
const hasTools = computed(() => connectionHasTools(capabilityConn.value, props.registry) || !!props.entry.sampleTools?.length)
const provides = computed(() => {
  const out: string[] = []
  if (connectionHasTables(capabilityConn.value, props.registry)) out.push(t('data.aboutCapTables'))
  if (connectionHasFiles(capabilityConn.value, props.registry)) out.push(t('data.aboutCapFiles'))
  if (hasTools.value) out.push(t('data.aboutCapTools'))
  return out
})

const toolNames = computed(() => props.entry.sampleTools || [])

// Sign-in methods. A registry connector names its own; a preset names the
// methods its server accepts, with the labels the MCP form uses for them.
const PRESET_AUTH_LABELS: Record<string, string> = {
  dcr: 'data.mcpAuthDcr', oauth: 'data.mcpAuthDcr', oauth_app: 'data.mcpAuthOauthApp',
  bearer: 'settings.mcpModal.authBearer', basic: 'settings.mcpModal.authBasic',
  api_key: 'settings.mcpModal.authApiKey', none: 'settings.mcpModal.authNone',
}
const PERSONAL_PRESET_AUTH = ['dcr', 'oauth', 'oauth_app']
const presetAuth = computed(() => {
  const allowed = props.entry.allowedAuth?.length ? props.entry.allowedAuth : (props.entry.defaultAuth ? [props.entry.defaultAuth] : [])
  return allowed
})
const authVariants = computed<Array<{ title: string; scopes: string[] }>>(() => {
  if (props.entry.kind === 'ds') {
    const byAuth = fields.value?.auth?.by_auth || {}
    return Object.keys(byAuth).map(key => ({ title: String(byAuth[key]?.title || key), scopes: byAuth[key]?.scopes || [] }))
  }
  return presetAuth.value.map(key => ({
    title: PRESET_AUTH_LABELS[key] ? t(PRESET_AUTH_LABELS[key]) : key,
    scopes: PERSONAL_PRESET_AUTH.includes(key) ? ['user'] : ['system'],
  }))
})
const signIn = computed(() => listOf(authVariants.value.map(v => v.title), 'disjunction'))
const credentials = computed(() => {
  const variants = authVariants.value
  if (!variants.length) return ''
  // A sign-in integration saves a method as each member's own whenever a
  // member can use it, even though an admin registers the app first; it is
  // shared only when no member can (a service account). Other connectors
  // let the admin choose for a method that allows both.
  const memberOnly = props.entry.uiForm === 'integration'
  const shared = variants.some(v => memberOnly ? !v.scopes.includes('user') : v.scopes.includes('system'))
  const personal = variants.some(v => v.scopes.includes('user'))
  if (shared && personal) return t('data.aboutCredBoth')
  return personal ? t('data.aboutCredPersonal') : t('data.aboutCredShared')
})

function schemaTitle(name: string, schema: any): string {
  const key = schema?.['ui:titleKey']
  return (key && te(key) ? t(key) : schema?.title) || name
}
function requiredTitles(schema: any): string[] {
  const properties = schema?.properties || {}
  return (schema?.required || [])
    .filter((name: string) => properties[name] && properties[name]['ui:hidden'] !== true)
    .map((name: string) => schemaTitle(name, properties[name]))
}
const PRESET_NEEDS: Record<string, string[]> = {
  oauth_app: ['data.clientId', 'data.clientSecret'],
  bearer: ['settings.mcpModal.bearerLabel'],
  api_key: ['settings.mcpModal.apiKeyLabel'],
  basic: ['settings.mcpModal.basicUsernameLabel', 'settings.mcpModal.basicPasswordLabel'],
}
const youWillNeed = computed(() => {
  if (props.entry.kind === 'ds') {
    const f = fields.value
    if (!f) return ''
    const auth = f.auth?.default
    const credentialSchema = (auth && f.credentials_by_auth?.[auth]) || f.credentials
    return listOf([...requiredTitles(f.config), ...requiredTitles(credentialSchema)])
  }
  const auth = props.entry.defaultAuth === 'oauth' ? 'dcr' : (props.entry.defaultAuth || '')
  return listOf((PRESET_NEEDS[auth] || []).map(key => t(key)))
})

const setup = computed(() => {
  const steps = Array.isArray(props.entry.setupGuide) ? props.entry.setupGuide : []
  if (!steps.length) return ''
  const guideType = props.entry.connectorKey || props.entry.type
  const localized = `data.setupGuides.${guideType}.0.title`
  const first = te(localized) ? t(localized) : String(steps[0]?.title || '')
  if (steps.length === 1) return first ? t('data.aboutSetupOne', { first }) : t('data.aboutSetupCount', { count: 1 })
  return first ? t('data.aboutSetupMany', { count: steps.length, first }) : t('data.aboutSetupCount', { count: steps.length })
})

const rows = computed(() => {
  const out: Array<{ key: string; label: string; value?: string; loading?: boolean }> = []
  if (provides.value.length) out.push({ key: 'provides', label: t('data.aboutProvides'), value: listOf(provides.value) })
  if (hasTools.value) {
    const fallback = props.entry.type === 'custom_api' ? t('data.aboutToolsPerEndpoint') : t('data.aboutToolsAfterConnect')
    const label = toolNames.value.length && props.entry.kind !== 'ds' ? t('data.exampleTools') : t('data.aboutCapTools')
    out.push({ key: 'tools', label, value: fallback })
  }
  const waiting = needsFields.value && loadingFields.value
  if (waiting || signIn.value) out.push({ key: 'sign-in', label: t('data.aboutSignIn'), value: signIn.value, loading: waiting })
  if (waiting || credentials.value) out.push({ key: 'credentials', label: t('data.aboutCredentials'), value: credentials.value, loading: waiting })
  if (waiting || youWillNeed.value) out.push({ key: 'need', label: t('data.aboutYouWillNeed'), value: youWillNeed.value, loading: waiting })
  if (setup.value) out.push({ key: 'setup', label: t('data.aboutSetup'), value: setup.value })
  if (props.entry.requiresLicense === 'enterprise') out.push({ key: 'plan', label: t('data.aboutPlan'), value: t('data.aboutPlanEnterprise') })
  return out
})
</script>

<script lang="ts">
// Shared across every About screen opened in this session.
const fieldsCache = new Map<string, any>()
</script>
