<template>
  <!-- Who the AI may notify outside the organization's own members. Off by
       default: `notify` then reaches members and pending invites only. Saves
       on its own, like the alert switches above it — it governs who mail may
       go to, not the transport. -->
  <SettingsSection :title="$t('settings.notifyRecipients.heading')" :description="$t('settings.notifyRecipients.description')">
    <div v-if="!loaded" class="text-sm text-ink-muted">{{ $t('common.loading') }}</div>
    <form v-else data-testid="notify-recipients-form" @submit.prevent="save">
      <SettingsRow :label="$t('settings.notifyRecipients.enableLabel')"
        :description="form.enabled ? $t('settings.notifyRecipients.enableOn') : $t('settings.notifyRecipients.enableOff')">
        <UToggle v-model="form.enabled" data-testid="notify-recipients-toggle" />
      </SettingsRow>

      <!-- The domains stay listed while the switch is off (dimmed): they are
           kept, and switching back on restores them. -->
      <div class="mt-6 transition-opacity" :class="form.enabled ? '' : 'opacity-50'">
        <SettingsRow :label="$t('settings.notifyRecipients.domainsLabel')" :description="$t('settings.notifyRecipients.domainsHint')"
          stacked for-id="notify-recipients-domain">
          <div class="flex items-center gap-2">
            <UInput
              id="notify-recipients-domain"
              v-model="domainInput"
              class="flex-1"
              dir="ltr"
              data-testid="notify-recipients-domain-input"
              :disabled="!form.enabled"
              :placeholder="$t('settings.notifyRecipients.domainPlaceholder')"
              @keydown.enter.prevent="addDomain"
              @keydown.,.prevent="addDomain"
            />
            <UButton type="button" color="gray" icon="i-heroicons-plus" :disabled="!form.enabled"
              data-testid="notify-recipients-add" @click="addDomain">
              {{ $t('settings.notifyRecipients.add') }}
            </UButton>
          </div>
          <p v-if="inputError" class="mt-1.5 text-xs text-red-600 dark:text-red-400" role="alert" data-testid="notify-recipients-input-error">
            {{ inputError }}
          </p>
          <div v-if="form.allowed_domains.length" class="flex flex-wrap gap-2 mt-3" data-testid="notify-recipients-domains">
            <span
              v-for="d in form.allowed_domains"
              :key="d"
              dir="ltr"
              class="inline-flex items-center gap-1 text-xs font-medium bg-surface-muted text-ink-2 rounded-md ps-2.5 pe-1 py-1"
            >
              {{ d }}
              <button
                type="button"
                class="flex items-center justify-center w-4 h-4 rounded text-ink-muted hover:text-ink hover:bg-surface-subtle disabled:pointer-events-none"
                :disabled="!form.enabled"
                :aria-label="$t('settings.notifyRecipients.removeDomainAria', { domain: d })"
                @click="removeDomain(d)"
              >
                <Icon name="heroicons:x-mark" class="h-3 w-3" />
              </button>
            </span>
          </div>
        </SettingsRow>
      </div>

      <SettingsFooter>
        <template #note>
          <span class="inline-flex items-start gap-1.5">
            <UIcon name="i-heroicons-information-circle" class="w-4 h-4 shrink-0" />
            <span>{{ $t('settings.notifyRecipients.note') }}</span>
          </span>
        </template>
        <UButton type="submit" color="blue" :loading="saving" :disabled="!isDirty || saving" data-testid="notify-recipients-save">
          {{ saving ? $t('settings.notifyRecipients.saving') : $t('settings.notifyRecipients.save') }}
        </UButton>
      </SettingsFooter>
    </form>
  </SettingsSection>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import SettingsSection from '~/components/settings/SettingsSection.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'

type Policy = { enabled: boolean; allowed_domains: string[] }

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const form = reactive<Policy>({ enabled: false, allowed_domains: [] })
const original = ref<Policy>({ enabled: false, allowed_domains: [] })
const loaded = ref(false)
const saving = ref(false)
const domainInput = ref('')
const inputError = ref('')

const isDirty = computed(() => JSON.stringify(form) !== JSON.stringify(original.value))

function apply(p: Policy) {
  form.enabled = !!p.enabled
  form.allowed_domains = [...(p.allowed_domains || [])]
  original.value = { enabled: form.enabled, allowed_domains: [...form.allowed_domains] }
}

async function load() {
  try {
    const res = await useMyFetch('/api/organization/notify-recipients')
    if (res.data.value) apply(res.data.value as Policy)
  } finally {
    loaded.value = true
  }
}

// The same rule the server applies: a plain domain, no address, wildcard or
// whitespace. A pasted address ("ann@acme.com") is a likely slip, so its
// domain is taken rather than refused.
function normalizeDomain(raw: string): string | null {
  let d = (raw || '').trim().toLowerCase()
  if (d.includes('@')) d = d.slice(d.lastIndexOf('@') + 1)
  if (!d || d.includes('*') || /\s/.test(d)) return null
  if (!d.includes('.') || d.startsWith('.') || d.endsWith('.') || d.length > 253) return null
  return d
}

function addDomain() {
  inputError.value = ''
  const parts = domainInput.value.split(',').map(p => p.trim()).filter(Boolean)
  if (!parts.length) return
  const rejected: string[] = []
  for (const p of parts) {
    const d = normalizeDomain(p)
    if (!d) { rejected.push(p); continue }
    if (!form.allowed_domains.includes(d)) form.allowed_domains.push(d)
  }
  // Keep what could not be added in the box so it can be corrected.
  domainInput.value = rejected.join(', ')
  if (rejected.length) inputError.value = t('settings.notifyRecipients.invalidDomain', { domain: rejected[0] })
}

function removeDomain(d: string) {
  form.allowed_domains = form.allowed_domains.filter(x => x !== d)
}

async function save() {
  // A domain typed but not yet added is part of what the admin means to save.
  if (domainInput.value.trim()) {
    addDomain()
    if (inputError.value) return
  }
  if (form.enabled && form.allowed_domains.length === 0) {
    inputError.value = t('settings.notifyRecipients.addDomainFirst')
    return
  }
  saving.value = true
  try {
    const res = await useMyFetch('/api/organization/notify-recipients', {
      method: 'PUT',
      body: { enabled: form.enabled, allowed_domains: form.allowed_domains },
    })
    if (res.status.value !== 'success') {
      toast.add({
        title: t('settings.notifyRecipients.saveFailed'),
        description: getErrorMessage(res.error.value, ''),
        color: 'red',
      })
      return
    }
    apply(res.data.value as Policy)
    toast.add({ title: t('settings.saved'), color: 'green' })
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>
