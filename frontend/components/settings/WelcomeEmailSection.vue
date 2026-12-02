<template>
  <!-- The welcome email new members get when they sign up. Saves on its own
       (like the alert switch above it): it governs which wording goes out,
       not the transport. The email is always sent; the switch only picks
       BOW's default wording or the organization's own. -->
  <SettingsSection :title="$t('settings.welcomeEmail.heading')" :description="$t('settings.welcomeEmail.description')">
    <div v-if="!loaded" class="text-sm text-ink-muted">{{ $t('common.loading') }}</div>
    <form v-else data-testid="welcome-email-form" @submit.prevent="save">
      <SettingsRow :label="$t('settings.welcomeEmail.customLabel')"
        :description="form.custom ? $t('settings.welcomeEmail.customOn') : $t('settings.welcomeEmail.customOff')">
        <UToggle v-model="form.custom" data-testid="welcome-email-custom" />
      </SettingsRow>

      <!-- Everything below the switch shows only while it is on: switched off,
           BOW's default goes out and there is nothing to edit. -->
      <div v-if="form.custom" class="mt-6 min-w-0">
        <!-- Editor beside a live preview. On wide screens the editor sets the
             row's height and the preview fills exactly that height (scrolling
             inside), so both columns start and end on the same line. -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <!-- Editor. The organization's text stays in the form while the
               switch is off, so switching back on restores it. -->
          <div class="space-y-5 min-w-0">
            <SettingsRow :label="$t('settings.welcomeEmail.subject')" stacked for-id="welcome-email-subject">
              <UInput id="welcome-email-subject" ref="subjectInput" data-testid="welcome-email-subject"
                :model-value="form.subject" :maxlength="SUBJECT_MAX"
                :placeholder="defaults.subject" dir="auto"
                @update:model-value="(v: string) => { form.subject = v }"
                @focus="lastField = 'subject'" />
            </SettingsRow>

            <!-- Prefilled with the current wording (BOW's default until the org
                 customizes it), so the admin edits it instead of starting blank. -->
            <SettingsRow :label="$t('settings.welcomeEmail.body')" stacked for-id="welcome-email-body">
              <div class="rounded-md border border-line focus-within:ring-2 focus-within:ring-blue-500/40 overflow-hidden">
                <!-- Placeholder tokens come from the server and are rendered as
                     data, never through $t: vue-i18n would read "{name}" as
                     interpolation. -->
                <div class="flex flex-wrap items-center gap-1 px-2 py-1.5 border-b border-line bg-surface-subtle">
                  <UTooltip :text="$t('settings.welcomeEmail.insertLabel')">
                    <UIcon name="i-heroicons-plus-circle" class="w-4 h-4 text-ink-muted me-0.5" :aria-label="$t('settings.welcomeEmail.insertLabel')" />
                  </UTooltip>
                  <UTooltip v-for="p in placeholders" :key="p" :text="placeholderLabel(p)">
                    <button type="button" :data-testid="`welcome-email-insert-${p}`" dir="ltr"
                      class="rounded-full border border-line bg-surface px-1.5 py-px font-mono text-[11px] text-ink hover:border-blue-400 hover:text-blue-600 dark:hover:text-blue-400 transition-colors"
                      @click="insertPlaceholder(p)">{{ token(p) }}</button>
                  </UTooltip>
                </div>
                <UTextarea id="welcome-email-body" ref="bodyInput" data-testid="welcome-email-body"
                  :model-value="form.body" :rows="18"
                  :maxlength="BODY_MAX" :placeholder="defaults.body" dir="auto" variant="none" class="font-mono text-sm"
                  @update:model-value="(v: string) => { form.body = v }"
                  @focus="lastField = 'body'" />
              </div>
            </SettingsRow>
          </div>

          <!-- Preview, drawn like a received email. Text interpolation only,
               never v-html: the admin's text is plain text. -->
          <div class="relative min-w-0">
          <div data-testid="welcome-email-preview"
            class="lg:absolute lg:inset-0 flex flex-col rounded-xl border border-line bg-surface shadow-sm overflow-hidden">
            <div class="shrink-0 flex items-center justify-between gap-3 px-4 py-2 border-b border-line bg-surface-subtle">
              <span class="inline-flex items-center gap-1.5 text-xs font-medium text-ink-muted">
                <UIcon name="i-heroicons-envelope" class="w-3.5 h-3.5" />
                {{ $t('settings.welcomeEmail.preview') }}
              </span>
            </div>
            <div class="shrink-0 px-5 pt-4 pb-3 border-b border-line space-y-1 text-xs">
              <div class="flex gap-2 min-w-0">
                <span class="w-12 shrink-0 text-ink-muted">{{ $t('settings.welcomeEmail.fromLabel') }}</span>
                <span class="text-ink truncate" dir="auto">{{ fromLine }}</span>
              </div>
              <div class="flex gap-2 min-w-0">
                <span class="w-12 shrink-0 text-ink-muted">{{ $t('settings.welcomeEmail.toLabel') }}</span>
                <span class="text-ink truncate" dir="ltr">{{ currentUserEmail }}</span>
              </div>
              <div class="pt-2 text-base font-semibold text-ink break-words" dir="auto"
                data-testid="welcome-email-preview-subject">{{ preview.subject }}</div>
            </div>
            <pre class="flex-1 min-h-0 overflow-y-auto px-5 py-4 whitespace-pre-wrap break-words font-sans text-sm text-ink-2 leading-relaxed" dir="auto"
              data-testid="welcome-email-preview-body">{{ preview.body }}</pre>
          </div>
          </div>
        </div>

        <div class="mt-1.5 flex items-start justify-between gap-4 text-xs text-ink-muted lg:w-1/2 lg:pe-3">
          <span>{{ $t('settings.welcomeEmail.plainTextHint') }}</span>
          <span class="shrink-0 tabular-nums" dir="ltr">{{ form.body.length }} / {{ BODY_MAX }}</span>
        </div>
      </div>

      <div v-if="form.custom && testResult" data-testid="welcome-email-test-result"
        class="mt-6 text-sm rounded-lg border px-4 py-3 flex items-start gap-3"
        :class="testResult.ok
          ? 'border-green-200 dark:border-green-900/60 bg-green-50 dark:bg-green-950/40 text-green-800 dark:text-green-200'
          : 'border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 text-red-800 dark:text-red-200'">
        <UIcon :name="testResult.ok ? 'i-heroicons-check-circle' : 'i-heroicons-x-circle'" class="w-4 h-4 shrink-0 mt-0.5" />
        <div class="min-w-0">
          <div class="font-medium">{{ testResult.text }}</div>
          <div v-if="testResult.detail" class="text-xs mt-0.5 opacity-90 break-words">{{ testResult.detail }}</div>
        </div>
      </div>

      <SettingsFooter>
        <template #note>
          <span v-if="dirty" class="text-amber-700 dark:text-amber-300">{{ $t('settings.welcomeEmail.unsaved') }}</span>
        </template>
        <UTooltip v-if="form.custom && currentUserEmail" :text="$t('settings.welcomeEmail.sendsTo', { email: currentUserEmail })">
          <UButton type="button" color="gray" :disabled="busy" :loading="testing" data-testid="welcome-email-test" @click="sendTest">
            {{ testing ? $t('settings.welcomeEmail.sendingTest') : $t('settings.welcomeEmail.sendTest') }}
          </UButton>
        </UTooltip>
        <UButton type="submit" color="blue" :disabled="busy || !dirty" :loading="saving" data-testid="welcome-email-save">
          {{ saving ? $t('settings.welcomeEmail.saving') : $t('settings.welcomeEmail.save') }}
        </UButton>
      </SettingsFooter>
    </form>
  </SettingsSection>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import SettingsSection from '~/components/settings/SettingsSection.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'

// Mirror the server's limits (organization_settings_schema.WelcomeEmailDraft).
const SUBJECT_MAX = 200
const BODY_MAX = 5000

const toast = useToast()
const { t } = useI18n()
const { data: authData } = useAuth()
const currentUserEmail = computed(() => (authData.value as any)?.email || '')

const loaded = ref(false)
const saving = ref(false)
const testing = ref(false)
const busy = computed(() => saving.value || testing.value)

// form.subject/body hold the organization's own wording even while
// form.custom is off, so switching back on restores it.
const form = reactive({ custom: false, subject: '', body: '' })
const saved = reactive({ custom: false, subject: '', body: '' })
const defaults = reactive({ subject: '', body: '' })
const placeholders = ref<string[]>([])
const preview = reactive({ subject: '', body: '' })
const testResult = ref<{ ok: boolean; text: string; detail?: string } | null>(null)

// "From" line of the preview: the organization's own sender when it has one.
const sender = reactive({ name: '', address: '' })
const fromLine = computed(() => {
  if (sender.name && sender.address) return `${sender.name} <${sender.address}>`
  return sender.address || sender.name || 'BOW'
})

const subjectInput = ref<any>(null)
const bodyInput = ref<any>(null)
const lastField = ref<'subject' | 'body'>('body')

const dirty = computed(() =>
  form.custom !== saved.custom || form.subject !== saved.subject || form.body !== saved.body)

function token(p: string) { return `{${p}}` }

function placeholderLabel(p: string) {
  const known = ['name', 'organization', 'agents', 'app_url']
  return known.includes(p) ? t(`settings.welcomeEmail.placeholder.${p}`) : ''
}

function applyServer(s: any) {
  defaults.subject = s.default_subject || ''
  defaults.body = s.default_body || ''
  // Not customized yet: start the editor from the default wording, so the
  // admin edits the existing text instead of a blank field.
  form.custom = !!s.custom
  form.subject = s.subject || defaults.subject
  form.body = s.body || defaults.body
  Object.assign(saved, { ...form })
  placeholders.value = Array.isArray(s.placeholders) ? s.placeholders : []
}

async function load() {
  const res = await useMyFetch('/api/organization/welcome-email')
  if (res.data.value) applyServer(res.data.value)
  try {
    const smtp = (await useMyFetch('/api/organization/smtp')).data.value as any
    sender.name = smtp?.from_name || ''
    sender.address = smtp?.from_address || ''
  } catch { /* preview falls back to "BOW" */ }
  loaded.value = true
  await refreshPreview()
}

/** The organization's wording: null for a part that is empty or still the default. */
function wording() {
  const part = (value: string, fallback: string) =>
    value.trim() && value.trim() !== fallback.trim() ? value : null
  return { subject: part(form.subject, defaults.subject), body: part(form.body, defaults.body) }
}

/** What would be sent right now: the default when the switch is off. */
function draft() {
  return form.custom ? wording() : { subject: null, body: null }
}

// The preview is rendered by the server (same code that sends the real email),
// debounced while the admin types.
let previewTimer: ReturnType<typeof setTimeout> | null = null
let previewSeq = 0
async function refreshPreview() {
  const seq = ++previewSeq
  if (!form.custom) return  // the preview is hidden while the switch is off
  const res = await useMyFetch('/api/organization/welcome-email/preview', { method: 'POST', body: draft() })
  if (seq !== previewSeq) return  // a newer draft is already on its way
  const p = res.data.value as any
  if (p) { preview.subject = p.subject; preview.body = p.body }
}
watch(() => [form.custom, form.subject, form.body], () => {
  if (!loaded.value) return
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(refreshPreview, 400)
})
onBeforeUnmount(() => { if (previewTimer) clearTimeout(previewTimer) })

function fieldElement(which: 'subject' | 'body'): HTMLInputElement | HTMLTextAreaElement | null {
  const comp = which === 'subject' ? subjectInput.value : bodyInput.value
  const root = comp?.$el as HTMLElement | undefined
  return (root?.querySelector?.(which === 'subject' ? 'input' : 'textarea') as any) || null
}

async function insertPlaceholder(p: string) {
  const which = lastField.value
  const el = fieldElement(which)
  const text = token(p)
  const current = form[which]
  const start = el?.selectionStart ?? current.length
  const end = el?.selectionEnd ?? current.length
  form[which] = current.slice(0, start) + text + current.slice(end)
  await nextTick()
  if (el) {
    el.focus()
    el.setSelectionRange(start + text.length, start + text.length)
  }
}

async function persist(body: any): Promise<boolean> {
  const res = await useMyFetch('/api/organization/welcome-email', { method: 'PUT', body })
  if (res.status.value !== 'success') {
    const detail = (res.error.value as any)?.data?.detail
    toast.add({
      title: t('settings.welcomeEmail.saveFailed'),
      description: typeof detail === 'string' ? detail : undefined,
      color: 'red',
    })
    return false
  }
  applyServer(res.data.value)
  return true
}

async function save() {
  saving.value = true
  testResult.value = null
  try {
    if (await persist({ custom: form.custom, ...wording() })) {
      toast.add({ title: t('settings.saved'), color: 'green' })
      await refreshPreview()
    }
  } finally {
    saving.value = false
  }
}

/** Sends what is in the editor now (saved or not) to the admin's own address. */
async function sendTest() {
  testing.value = true
  testResult.value = null
  try {
    const res = await useMyFetch('/api/organization/welcome-email/test', { method: 'POST', body: draft() })
    if (res.status.value !== 'success') {
      const detail = (res.error.value as any)?.data?.detail
      testResult.value = { ok: false, text: t('settings.welcomeEmail.testFailed'), detail: typeof detail === 'string' ? detail : undefined }
      return
    }
    const data = res.data.value as any
    testResult.value = data?.success
      ? { ok: true, text: t('settings.welcomeEmail.testSent', { email: data.recipient }) }
      : { ok: false, text: t('settings.welcomeEmail.testFailed'), detail: data?.error || undefined }
  } finally {
    testing.value = false
  }
}

onMounted(async () => {
  try { await load() } catch { loaded.value = true }
})
</script>
