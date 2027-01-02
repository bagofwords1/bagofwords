<template>
  <div>
    <form @submit.prevent="handleSubmit" class="space-y-4">
      <h4 class="connection-heading">{{ $t('data.formSectionConnection') }}</h4>
      <div>
        <label for="integration-name" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.connectionName') }}</label>
        <input id="integration-name" v-model="form.name" type="text" :placeholder="props.integrationTitle"
               class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
      </div>

      <div v-if="loadingFields" class="text-xs text-ink-muted">{{ $t('common.loading') }}</div>
      <template v-else>
        <div class="connection-divided space-y-4" data-testid="integration-sign-in">
        <h4 class="connection-heading">{{ $t('data.formSectionSignIn') }}</h4>
        <p class="text-xs leading-5 text-ink-muted">{{ isSharedAuth ? $t('data.integrationSharedSetupHint') : $t('data.integrationSetupHint') }}</p>
        <SetupGuide :type="props.integrationType" :steps="setupGuide" :default-open="!isEditMode" />
        <!-- Only when the registry offers more than one admin option (e.g.
             Google Drive: OAuth client vs. shared service account). Fixed in
             edit mode: switching changes who the connection runs as. -->
        <div v-if="authOptions.length > 1" class="flex flex-col">
          <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.authMethod') }}</label>
          <USelectMenu
            v-model="selectedAuth"
            :options="authOptions"
            option-attribute="label"
            value-attribute="value"
            :disabled="isEditMode"
          />
        </div>
        <div v-for="field in credentialFields" :key="field.key" class="flex flex-col">
          <label :for="`integration-${field.key}`" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            {{ field.title }}
            <span v-if="field.required" class="text-red-500" aria-hidden="true">*</span>
          </label>
          <input
            v-if="field.type === 'string' && field.format !== 'textarea'"
            :id="`integration-${field.key}`"
            :type="field.format === 'password' ? 'password' : 'text'"
            v-model="form.credentials[field.key]"
            :placeholder="isEditMode && field.format === 'password' ? $t('settings.mcpModal.unchanged') : ''"
            class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500"
          />
          <textarea
            v-else-if="field.type === 'string' && field.format === 'textarea'"
            v-model="form.credentials[field.key]"
            class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500"
          />
          <UCheckbox v-else-if="field.type === 'boolean'" v-model="form.credentials[field.key]">{{ field.title }}</UCheckbox>
          <input v-else v-model="form.credentials[field.key]"
                 class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          <FieldHint :text="field.description" class="mt-1.5" />
        </div>
        </div>

        <!-- Connection settings the registry marks `ui:integration` (e.g. an
             Outlook shared mailbox and its search index). -->
        <div v-if="configFields.length" class="connection-divided space-y-4" data-testid="integration-config">
          <h4 class="connection-heading">{{ $t('data.formSectionOptional') }}</h4>
          <div v-for="field in configFields" :key="field.key" class="flex flex-col" :data-testid="`config-${field.key}`">
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ field.title }}</label>
            <USelectMenu
              v-if="field.options"
              v-model="form.config[field.key]"
              :options="field.options"
              option-attribute="label"
              value-attribute="value"
            />
            <UInput
              v-else-if="field.type === 'integer' || field.type === 'number'"
              v-model.number="form.config[field.key]"
              type="number"
              :min="field.minimum"
              :max="field.maximum"
            />
            <UInput v-else v-model="form.config[field.key]" type="text" />
            <FieldHint :text="field.description" class="mt-1.5" />
          </div>
          <div v-if="indexNeedsMailbox" class="text-xs text-red-600 dark:text-red-400" data-testid="index-needs-mailbox">
            {{ $t('data.mailIndex.needsMailbox') }}
          </div>
        </div>
      </template>

      <div class="flex items-start gap-2 text-xs leading-5 text-ink-muted">
        <UIcon name="heroicons-information-circle" class="mt-0.5 h-4 w-4 flex-none" />
        <div>
          {{ isSharedAuth ? $t('data.integrationSharedAfterSaveHint') : $t('data.integrationAfterSaveHint') }}
        </div>
      </div>

      <CreatePublicAgentToggle
        v-if="!isEditMode"
        v-model:enabled="createAgent"
        v-model:name="agentName"
        :title="props.integrationTitle"
        noun="integration"
      />

      <div v-if="testResult" :class="['text-xs px-3 py-2 rounded', testResult.success ? 'bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300' : 'bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300']">
        {{ testResult.message }}
      </div>

      <div class="connection-form-actions flex items-center justify-between pt-2">
        <UButton
          color="white"
          size="sm"
          :loading="testing"
          :disabled="hasMissingRequired || indexNeedsMailbox"
          @click="onTest"
        >
          {{ $t('data.testCredentials') }}
        </UButton>
        <div class="flex items-center gap-2">
          <UButton color="gray" variant="ghost" size="sm" @click="emit('cancel')">{{ $t('data.cancel') }}</UButton>
          <UButton type="submit" color="blue" size="sm" :loading="submitting" :disabled="!form.name || hasMissingRequired || indexNeedsMailbox">
            {{ isEditMode ? $t('data.save') : $t('data.saveIntegration') }}
          </UButton>
        </div>
      </div>
    </form>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import SetupGuide from '~/components/datasources/SetupGuide.vue'
import FieldHint from '~/components/connections/FieldHint.vue'

const props = defineProps<{
  integrationType: string
  integrationTitle?: string
  editConnection?: any
}>()
const emit = defineEmits<{
  (e: 'saved', connection: any): void
  (e: 'cancel'): void
}>()

const toast = useToast()
const { t, te } = useI18n()
const isEditMode = computed(() => !!props.editConnection)

interface FieldSpec {
  key: string
  title: string
  type: string
  format?: string
  description?: string
  required: boolean
}

// The integration's admin credential schema — pulled from the registry's
// `/data_sources/<type>/fields` endpoint. The form renders whatever the
// registry declares, so adding a new integration is a registry change + an
// icon, no code change here.
const fieldsByAuth = ref<Record<string, any>>({})
const authMeta = ref<Record<string, any>>({})
const defaultAuth = ref<string>('')
const selectedAuth = ref<string>('')
const loadingFields = ref(true)
const setupGuide = ref<any[] | null>(null)
const authOptions = computed(() =>
  Object.keys(fieldsByAuth.value).map((k) => ({ label: authMeta.value[k]?.title || k, value: k }))
)
// A variant that can't run as a user (service account) makes the connection
// shared: system_only, one admin-side catalog, no per-user sign-in.
const isSharedAuth = computed(() => {
  const scopes = authMeta.value[selectedAuth.value]?.scopes
  return Array.isArray(scopes) && !scopes.includes('user')
})
// What create / test send for the chosen variant. The default variant keeps
// the original payload (config {}) so existing behavior is unchanged.
function authPayload() {
  const config: Record<string, any> = configValues()
  if (selectedAuth.value && selectedAuth.value !== defaultAuth.value) config.auth_type = selectedAuth.value
  return isSharedAuth.value
    ? { config, auth_policy: 'system_only', allowed_user_auth_modes: [] }
    : { config, auth_policy: 'user_required', allowed_user_auth_modes: ['oauth'] }
}
const credentialFields = computed<FieldSpec[]>(() => {
  const schema = fieldsByAuth.value[selectedAuth.value]
  if (!schema) return []
  const props = (schema.properties || {})
  const req = schema.required || []
  return Object.keys(props).map((k) => {
    const f = props[k] || {}
    return {
      key: k,
      title: f.title || k,
      type: f.type || 'string',
      format: f['ui:type'] === 'password' ? 'password' : (f['ui:type'] === 'textarea' ? 'textarea' : f.format),
      description: f.description,
      required: req.includes(k),
    }
  })
})
// Config fields the registry opts into this form with `ui:integration`. Most
// integrations declare none, and the form is then credentials only.
interface ConfigFieldSpec {
  key: string
  title: string
  description?: string
  type: string
  minimum?: number
  maximum?: number
  default?: any
  options?: { label: string, value: any }[]
  showWhenIndexed: boolean
}
const configSchema = ref<Record<string, any>>({})
function schemaText(key?: string): string | undefined {
  return key && te(key) ? t(key) : undefined
}
const allConfigFields = computed<ConfigFieldSpec[]>(() => {
  const properties = configSchema.value?.properties || {}
  return Object.keys(properties)
    .filter((k) => properties[k]?.['ui:integration'] === true)
    .map((k) => {
      const f = properties[k]
      const variant = Array.isArray(f.anyOf) ? f.anyOf.find((v: any) => v?.type && v.type !== 'null') : null
      return {
        key: k,
        title: schemaText(f['ui:titleKey']) ?? f.title ?? k,
        description: schemaText(f['ui:descriptionKey']) ?? f.description,
        type: f.type || variant?.type || 'string',
        minimum: f.minimum,
        maximum: f.maximum,
        default: f.default,
        options: Array.isArray(f.enum)
          ? f.enum.map((value: any) => ({
              value,
              label: schemaText(f['ui:enumLabelKeys']?.[value]) ?? f['ui:enumLabels']?.[value] ?? String(value),
            }))
          : undefined,
        showWhenIndexed: k.startsWith('index_'),
      }
    })
})
// The index's own knobs (how far back, which folders) only matter once an
// index is on.
const indexOn = computed(() => !!form.config.mail_index && form.config.mail_index !== 'none')
const configFields = computed(() => allConfigFields.value.filter((f) => !f.showWhenIndexed || indexOn.value))
const indexNeedsMailbox = computed(() =>
  allConfigFields.value.some((f) => f.key === 'mailbox') && indexOn.value && !String(form.config.mailbox || '').trim()
)
// Runs after either load (field schema, connection detail) finishes, since
// they race in edit mode.
function applyStoredConfig() {
  for (const f of allConfigFields.value) {
    const v = storedConfig.value[f.key]
    if (v !== undefined && v !== null) form.config[f.key] = v
  }
}
function seedConfigDefaults() {
  for (const f of allConfigFields.value) {
    if (form.config[f.key] === undefined && f.default !== undefined && f.default !== null) form.config[f.key] = f.default
  }
}
// What the form's config fields contribute to the saved config: blanks are
// sent as null so clearing a field clears it on the connection too.
function configValues(): Record<string, any> {
  const out: Record<string, any> = {}
  for (const f of allConfigFields.value) {
    const v = form.config[f.key]
    out[f.key] = (v === '' || v === undefined || (typeof v === 'number' && Number.isNaN(v))) ? (f.default ?? null) : v
  }
  return out
}
// The connection's stored config, kept so an edit sends back every key this
// form does not show (auth_type, action scopes, ...).
const storedConfig = ref<Record<string, any>>({})

// In edit mode a blank field means "keep existing" (the PUT strips blanks),
// which covers secrets in textareas too (a service-account key).
const hasMissingRequired = computed(() =>
  credentialFields.value.some(f => f.required && !form.credentials[f.key] && !(isEditMode.value && (f.format === 'password' || f.format === 'textarea')))
)

const form = reactive<{ name: string, credentials: Record<string, any>, config: Record<string, any> }>({
  name: props.integrationTitle || '',
  credentials: {},
  config: {},
})

// "Auto-create a public agent" — sensible default for the common case where
// admin enables the integration so users in the org can use it immediately.
// Admin can uncheck if they want to enable the integration but stage agent
// creation separately (e.g., to set up access controls first).
const createAgent = ref(true)
const agentName = ref(props.integrationTitle || '')
watch(() => props.integrationTitle, (t) => {
  if (t && !agentName.value) agentName.value = t
})

const submitting = ref(false)
const testing = ref(false)
const testResult = ref<{ success: boolean; message: string } | null>(null)

async function onTest() {
  testing.value = true
  testResult.value = null
  try {
    const credentials: Record<string, any> = {}
    for (const [k, v] of Object.entries(form.credentials)) {
      if (v !== null && v !== undefined && v !== '') credentials[k] = v
    }
    // For per-user integrations, test-connection verifies that the admin
    // app credentials are well-formed (token can be acquired); it doesn't
    // touch any user-owned files.
    const response = await useMyFetch('/connections/test-params', {
      method: 'POST',
      body: {
        name: form.name || 'test',
        type: props.integrationType,
        credentials,
        ...authPayload(),
      },
    })
    // useMyFetch resolves (never throws) on HTTP errors — surface them as a
    // failed test instead of showing nothing.
    if (response.error?.value) {
      const err: any = response.error.value
      testResult.value = { success: false, message: err?.data?.detail || err?.message || t('data.testFailed') }
    } else {
      testResult.value = response.data.value as any
    }
  } catch (e: any) {
    testResult.value = { success: false, message: e?.data?.detail || String(e) }
  } finally {
    testing.value = false
  }
}

async function loadFields() {
  loadingFields.value = true
  try {
    const { data } = await useMyFetch(`/data_sources/${props.integrationType}/fields`, {
      method: 'GET',
      // The admin form needs the "system credentials" variant (admin OAuth
      // app). The per-user OAuth variant (empty schema) is used by the
      // user-signin modal, not here.
    })
    const payload = data.value as any
    fieldsByAuth.value = payload?.credentials_by_auth || {}
    authMeta.value = payload?.auth?.by_auth || {}
    setupGuide.value = payload?.setup_guide || null
    configSchema.value = payload?.config || {}
    applyStoredConfig()
    seedConfigDefaults()
    // Pick the auth variant that isn't the empty "oauth" delegated one. By
    // convention the admin variant is the registry's default.
    defaultAuth.value = payload?.auth?.default || Object.keys(fieldsByAuth.value)[0] || ''
    if (!selectedAuth.value || !fieldsByAuth.value[selectedAuth.value]) selectedAuth.value = defaultAuth.value
  } catch (e: any) {
    toast.add({ title: t('data.loadFieldsFailed'), description: e?.data?.detail || String(e), color: 'red' })
  } finally {
    loadingFields.value = false
  }
}

watch(() => props.integrationType, async (t) => {
  if (t) await loadFields()
}, { immediate: true })

watch(() => props.editConnection, async (conn) => {
  if (!conn) return
  // Load non-secret credential values via /connections/{id} so admins can
  // edit existing OAuth app config without re-entering everything.
  try {
    const { data } = await useMyFetch(`/connections/${conn.id}`, { method: 'GET' })
    const detail = data.value as any
    if (detail) {
      form.name = detail.name || ''
      let cfg: any = detail.config || {}
      if (typeof cfg === 'string') { try { cfg = JSON.parse(cfg) } catch { cfg = {} } }
      if (cfg?.auth_type) selectedAuth.value = cfg.auth_type
      storedConfig.value = cfg && typeof cfg === 'object' ? cfg : {}
      applyStoredConfig()
      const meta = detail.credentials_meta || {}
      // Copy in non-secret fields only — secrets stay blank with "unchanged"
      // placeholder. The backend treats blank as "keep existing".
      for (const f of credentialFields.value) {
        if (f.format !== 'password' && meta[f.key] !== undefined) {
          form.credentials[f.key] = meta[f.key]
        }
      }
    }
  } catch {}
}, { immediate: true })

async function handleSubmit() {
  submitting.value = true
  try {
    // Strip blanks so they don't overwrite secrets in edit mode.
    const credentials: Record<string, any> = {}
    for (const [k, v] of Object.entries(form.credentials)) {
      if (v !== null && v !== undefined && v !== '') credentials[k] = v
    }

    if (isEditMode.value && props.editConnection) {
      const response = await useMyFetch(`/connections/${props.editConnection.id}`, {
        method: 'PUT',
        // Config goes along only when this integration has settings here;
        // it is the stored config with this form's fields laid over it.
        body: allConfigFields.value.length
          ? { name: form.name, credentials, config: { ...storedConfig.value, ...configValues() } }
          : { name: form.name, credentials },
      })
      // useMyFetch resolves (never throws) on HTTP errors — surface them
      // instead of silently doing nothing.
      if (response.error.value) {
        toast.add({
          title: t('data.updateIntegrationFailed'),
          description: (response.error.value as any)?.data?.detail || (response.error.value as any)?.message,
          color: 'red',
        })
        return
      }
      if (response.data.value) emit('saved', response.data.value)
      return
    }

    // Create the connection first — it has to exist before we can link an
    // agent to it.
    const connResponse = await useMyFetch('/connections', {
      method: 'POST',
      body: {
        name: form.name,
        type: props.integrationType,
        credentials,
        // Per-user variants are user_required (the admin enables the org-level
        // OAuth app; each user signs in). A shared variant is system_only.
        ...authPayload(),
      },
    })
    // A failed create must NOT emit 'saved' — the parent would toast
    // "Connection created" and close the modal over a null connection.
    if (connResponse.error.value) {
      toast.add({
        title: t('data.createIntegrationFailed'),
        description: (connResponse.error.value as any)?.data?.detail || (connResponse.error.value as any)?.message,
        color: 'red',
      })
      return
    }
    const connection = connResponse.data.value as any
    if (!connection?.id) return

    // Optionally auto-create a public agent linked to this connection. This
    // is best-effort: if it fails (e.g., duplicate name), we still surface
    // the successful integration save and toast the agent failure.
    if (createAgent.value) {
      try {
        await createPublicAgent(connection.id, {
          name: agentName.value || props.integrationTitle || form.name,
          type: props.integrationType,
        })
        toast.add({
          title: t('data.integrationReady'),
          description: t('data.integrationReadyDesc', { name: form.name }),
          color: 'green',
        })
      } catch (e: any) {
        toast.add({
          title: t('data.integrationAgentFailed'),
          description: e?.data?.detail || String(e),
          color: 'yellow',
        })
      }
    }

    emit('saved', connection)
  } catch (e: any) {
    toast.add({
      title: isEditMode.value ? t('data.updateIntegrationFailed') : t('data.createIntegrationFailed'),
      description: e?.data?.detail || String(e),
      color: 'red',
    })
  } finally {
    submitting.value = false
  }
}
</script>
