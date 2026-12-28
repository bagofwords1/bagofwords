<template>
  <div>
    <SettingsLoading v-if="!loaded" />

    <form v-else @submit.prevent="save">
      <SettingsSection :title="$t(`${K}.webTitle`)">
        <SettingsRow :label="$t(`${K}.sessionLabel`)" :description="$t(`${K}.sessionHint`)" for-id="security-session">
          <USelect id="security-session" v-model="form.session_lifetime_hours" :options="sessionOptions"
            option-attribute="label" value-attribute="value" class="w-56" data-testid="security-session" />
        </SettingsRow>
      </SettingsSection>

      <SettingsSection :title="$t(`${K}.channelsTitle`)" :description="$t(`${K}.channelsHint`)">
        <SettingsRow v-for="channel in channels" :key="channel.key" :label="$t(`${K}.channels.${channel.name}`)"
          :description="$t(channel.silent ? `${K}.channelSilent` : `${K}.channelPrompt`)" :for-id="`security-${channel.key}`">
          <USelect :id="`security-${channel.key}`" v-model="form[channel.key]" :options="reverifyOptions(channel.key)"
            option-attribute="label" value-attribute="value" class="w-56" :data-testid="`security-${channel.key}`" />
        </SettingsRow>
      </SettingsSection>

      <SettingsSection :title="$t(`${K}.apiKeysTitle`)">
        <SettingsRow :label="$t(`${K}.apiKeyLabel`)" :description="$t(`${K}.apiKeyHint`)" for-id="security-api-key">
          <USelect id="security-api-key" v-model="form.api_key_max_lifetime_days" :options="apiKeyOptions"
            option-attribute="label" value-attribute="value" class="w-56" data-testid="security-api-key" />
        </SettingsRow>
      </SettingsSection>

      <SettingsSection :title="$t(`${K}.connectedTitle`)">
        <SettingsRow :label="$t(`${K}.mcpLabel`)" :description="$t(`${K}.mcpHint`)" for-id="security-mcp">
          <USelect id="security-mcp" v-model="form.mcp_token_lifetime_days" :options="mcpOptions"
            option-attribute="label" value-attribute="value" class="w-56" data-testid="security-mcp" />
        </SettingsRow>
      </SettingsSection>

      <SettingsFooter>
        <template #note>
          <span class="inline-flex items-start gap-1.5">
            <UIcon name="i-heroicons-information-circle" class="w-4 h-4 shrink-0" />
            <span>{{ $t(`${K}.removalNote`) }}</span>
          </span>
        </template>
        <UButton type="submit" color="blue" :disabled="!dirty" :loading="saving" data-testid="security-save">
          {{ $t(`${K}.save`) }}
        </UButton>
      </SettingsFooter>
    </form>
  </div>
</template>

<script setup lang="ts">
import SettingsSection from '~/components/settings/SettingsSection.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'

// How long each kind of sign-in lasts. Every value is a plain whole number in
// the organization settings, range-checked by the backend
// (backend/app/services/access_lifetime.py); the defaults below are the
// product's behaviour from before these settings existed.
definePageMeta({ auth: true, permissions: ['manage_settings'] })

const K = 'settings.securityPage'
const toast = useToast()
const { t } = useI18n()

const DEFAULTS: Record<string, number> = {
  session_lifetime_hours: 168,
  whatsapp_reverify_days: 0,
  email_reverify_days: 0,
  slack_reverify_days: 0,
  teams_reverify_days: 0,
  google_chat_reverify_days: 0,
  api_key_max_lifetime_days: 0,
  mcp_token_lifetime_days: 0,
}

// WhatsApp and email people get a sign-in link; the workspace chat apps are
// re-checked against the workspace directory without a prompt.
const channels = [
  { name: 'whatsapp', key: 'whatsapp_reverify_days', silent: false },
  { name: 'email', key: 'email_reverify_days', silent: false },
  { name: 'slack', key: 'slack_reverify_days', silent: true },
  { name: 'teams', key: 'teams_reverify_days', silent: true },
  { name: 'google_chat', key: 'google_chat_reverify_days', silent: true },
]

const form = reactive<Record<string, number>>({ ...DEFAULTS })
const stored = ref<Record<string, number>>({ ...DEFAULTS })
const loaded = ref(false)
const saving = ref(false)

const changedKeys = computed(() => Object.keys(DEFAULTS).filter(key => Number(form[key]) !== stored.value[key]))
const dirty = computed(() => changedKeys.value.length > 0)

type Option = { value: number, label: string }

// The offered choices, plus the stored value when it is none of them (set
// through the API), so opening the page never changes a setting by itself.
function withStored(options: Option[], key: string, label: (n: number) => string): Option[] {
  const current = stored.value[key]
  if (options.some(o => o.value === current)) return options
  return [...options, { value: current, label: label(current) }].sort((a, b) => a.value - b.value)
}

const hoursLabel = (n: number) => {
  if (n === 1) return t(`${K}.oneHour`)
  return n % 24 === 0 && n > 24 ? t(`${K}.days`, { n: n / 24 }) : t(`${K}.hours`, { n })
}

const sessionOptions = computed(() => withStored(
  [1, 8, 24, 72].map(n => ({ value: n, label: hoursLabel(n) }))
    .concat([{ value: 168, label: t(`${K}.defaultOption`, { value: hoursLabel(168) }) }]),
  'session_lifetime_hours', hoursLabel,
))

const everyLabel = (n: number) => (n === 1 ? t(`${K}.everyDay`) : t(`${K}.everyDays`, { n }))
function reverifyOptions(key: string): Option[] {
  return withStored(
    [{ value: 0, label: t(`${K}.defaultOption`, { value: t(`${K}.never`) }) }]
      .concat([7, 30, 90, 180].map(n => ({ value: n, label: everyLabel(n) }))),
    key, everyLabel,
  )
}

const daysLabel = (n: number) => (n === 1 ? t(`${K}.oneDay`) : t(`${K}.days`, { n }))
const apiKeyOptions = computed(() => withStored(
  [{ value: 0, label: t(`${K}.defaultOption`, { value: t(`${K}.noLimit`) }) }]
    .concat([30, 90, 180, 365].map(n => ({ value: n, label: daysLabel(n) }))),
  'api_key_max_lifetime_days', daysLabel,
))
const mcpOptions = computed(() => withStored(
  [{ value: 0, label: t(`${K}.defaultOption`, { value: t(`${K}.mcpRenewed`) }) }]
    .concat([7, 30, 90, 180, 365].map(n => ({ value: n, label: daysLabel(n) }))),
  'mcp_token_lifetime_days', daysLabel,
))

function apply(config: any) {
  for (const key of Object.keys(DEFAULTS)) {
    const raw = config?.[key]
    const value = typeof raw === 'object' && raw !== null ? raw.value : raw
    stored.value[key] = Number.isInteger(value) ? value : DEFAULTS[key]
    form[key] = stored.value[key]
  }
}

async function load() {
  const res = await useMyFetch('/api/organization/settings')
  if (res.status.value === 'success') apply((res.data.value as any)?.config)
  else toast.add({ title: t('settings.failedToLoad'), color: 'red' })
  loaded.value = true
}

async function save() {
  if (!dirty.value) return
  saving.value = true
  // USelect hands back strings; the backend takes whole numbers only.
  const config = Object.fromEntries(changedKeys.value.map(key => [key, Number(form[key])]))
  const res = await useMyFetch('/api/organization/settings', { method: 'PUT', body: { config } })
  saving.value = false
  if (res.status.value === 'success') {
    apply((res.data.value as any)?.config)
    toast.add({ title: t(`${K}.saved`), color: 'green' })
  } else {
    toast.add({
      title: t('settings.failedToSave'),
      description: (res.error.value as any)?.data?.detail || (res.error.value as any)?.message,
      color: 'red',
    })
  }
}

onMounted(load)
</script>
