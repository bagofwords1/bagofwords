<!--
  Chat card for update_branding: an admin changes the organization's
  branding from a conversation.

  - Preparing: the agent is working out the change.
  - Confirm: every field that would change, old value → new, a swatch strip
    of the proposed look, and Apply / Cancel. It changes the workspace for
    every member, and the card says so.
  - Saving → Updated / Reset: the same rows, now as what was done, and a link
    to Settings → Branding. The workspace repaints at once.
  - Declined / timed out / already so / refused / failed: a one-line header.
-->
<template>
  <div class="min-w-0" data-testid="update-branding-tool">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-swatch" :expanded="toolHeaderExpanded" :error="phase === 'failed'" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
        <template v-if="phase === 'preparing'">{{ t('tools.updateBranding.preparing') }}</template>
        <template v-else-if="phase === 'confirm'">{{ readonly ? t('tools.updateBranding.waiting') : t('tools.updateBranding.confirm') }}</template>
        <template v-else-if="phase === 'saving'">{{ t('tools.updateBranding.saving') }}</template>
        <template v-else-if="phase === 'done'">{{ isReset ? t('tools.updateBranding.resetDone') : t('tools.updateBranding.updated') }}</template>
        <template v-else-if="phase === 'unchanged'">{{ t('tools.updateBranding.unchanged') }}</template>
        <template v-else-if="phase === 'cancelled'">{{ outputStatus === 'timed_out' ? t('tools.updateBranding.timedOut') : t('tools.updateBranding.cancelled') }}</template>
        <template v-else-if="outputStatus === 'permission_denied'">{{ t('tools.updateBranding.denied') }}</template>
        <template v-else>{{ t('tools.updateBranding.failed') }}</template>
      </template>
    </ToolCallHeader>
    <div v-show="toolHeaderExpanded || phase === 'confirm'" class="tool-call-details w-full min-w-0 mt-2">

      <div v-if="phase === 'failed' && message" class="text-chat-2 text-gray-500 dark:text-gray-400 ms-1 mb-2 max-w-chat" dir="auto" data-testid="update-branding-message">{{ message }}</div>

      <Transition name="fade" appear>
        <div
          v-if="rows.length"
          class="rounded-lg border bg-white dark:bg-gray-900 max-w-chat"
          :class="phase === 'confirm' ? 'border-amber-200 dark:border-amber-900/60' : 'border-gray-200 dark:border-gray-800'"
          data-testid="update-branding-card"
        >
          <!-- Header -->
          <div class="px-3 pt-2.5 pb-2">
            <div class="flex items-center gap-2 min-w-0">
              <Icon name="heroicons-swatch" class="w-4 h-4 text-gray-500 flex-shrink-0" />
              <span class="text-sm font-medium text-gray-800 dark:text-gray-200 truncate">{{ t('tools.updateBranding.title') }}</span>
              <span v-if="organizationName" class="text-chat-3 text-ink-muted truncate" dir="auto">{{ organizationName }}</span>
              <span class="flex-1"></span>
              <!-- The proposed look at a glance: page, accent, corners. -->
              <span
                class="inline-flex items-center gap-1.5 px-1.5 py-1 border border-gray-200 dark:border-gray-700 flex-shrink-0"
                :style="{ background: swatch.page, borderRadius: swatch.radius }"
                :title="t('tools.updateBranding.preview')"
                data-testid="update-branding-preview"
              >
                <span class="text-[10px] leading-none font-semibold" :style="{ color: swatch.ink }">Aa</span>
                <span class="w-6 h-3" :style="{ background: swatch.accent, borderRadius: swatch.radius }"></span>
              </span>
            </div>
            <div v-if="phase === 'confirm'" class="mt-1.5 text-chat-2 text-amber-700 dark:text-amber-400 flex items-start gap-1" data-testid="update-branding-everyone">
              <Icon name="heroicons-users" class="w-3 h-3 mt-0.5 flex-shrink-0" />
              <span>{{ isReset ? t('tools.updateBranding.resetWarning') : t('tools.updateBranding.everyone') }}</span>
            </div>
          </div>

          <!-- What changes -->
          <div class="border-t border-gray-100 dark:border-gray-800 px-3 py-2">
            <table class="w-full text-chat-2" data-testid="update-branding-changes">
              <tbody>
                <tr v-for="r in rows" :key="r.field" class="text-gray-700 dark:text-gray-300 align-top" :data-field="r.field">
                  <td class="pe-3 py-0.5 text-ink-muted whitespace-nowrap">{{ r.label }}</td>
                  <td class="py-0.5 min-w-0">
                    <span class="inline-flex items-center gap-1 flex-wrap">
                      <span class="inline-flex items-center gap-1 text-ink-muted line-through decoration-gray-300 dark:decoration-gray-600" data-part="before">
                        <span v-if="r.beforeColor" class="w-2.5 h-2.5 rounded-sm border border-gray-300 dark:border-gray-600" :style="{ background: r.beforeColor }"></span>
                        <span dir="auto">{{ r.before }}</span>
                      </span>
                      <Icon name="heroicons-arrow-right" class="w-3 h-3 text-ink-muted rtl:rotate-180 flex-shrink-0" />
                      <span class="inline-flex items-center gap-1 font-medium" data-part="after">
                        <span v-if="r.afterColor" class="w-2.5 h-2.5 rounded-sm border border-gray-300 dark:border-gray-600" :style="{ background: r.afterColor }"></span>
                        <span dir="auto">{{ r.after }}</span>
                      </span>
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Confirm actions -->
          <div v-if="interactive" class="border-t border-gray-100 dark:border-gray-800 px-3 py-2" data-testid="update-branding-confirm">
            <div v-if="reason" class="mb-1.5 text-chat-2 text-gray-500 dark:text-gray-400 italic" dir="auto">{{ reason }}</div>
            <div class="flex items-center gap-2">
              <span class="flex-1"></span>
              <button
                class="px-2.5 py-1 text-chat-2 rounded-md text-ink-muted hover:text-ink-2 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 inline-flex items-center gap-1"
                :disabled="responding"
                data-testid="update-branding-cancel"
                @click="respond(false)"
              >
                <Spinner v-if="responding && pendingChoice === false" class="w-3 h-3" />
                {{ t('tools.updateBranding.cancel') }}
              </button>
              <button
                class="px-2.5 py-1 text-chat-2 font-medium rounded-md text-white disabled:opacity-50 inline-flex items-center gap-1"
                :class="isReset ? 'bg-red-600 hover:bg-red-700' : 'bg-blue-600 hover:bg-blue-700'"
                :disabled="responding"
                data-testid="update-branding-approve"
                @click="respond(true)"
              >
                <Spinner v-if="responding && pendingChoice === true" class="w-3 h-3" />
                {{ isReset ? t('tools.updateBranding.approveReset') : t('tools.updateBranding.approve') }}
              </button>
            </div>
            <div v-if="respondError" class="mt-1 text-chat-2 text-red-500">{{ respondError }}</div>
          </div>

          <!-- Result footer -->
          <div v-if="phase === 'done' && !readonly" class="border-t border-gray-100 dark:border-gray-800 px-3 py-1.5 flex items-center gap-3 text-chat-2 text-ink-muted" data-testid="update-branding-result">
            <span>{{ t('tools.updateBranding.appliedToAll') }}</span>
            <span class="flex-1"></span>
            <NuxtLink to="/settings/branding" class="text-blue-600 hover:text-blue-800 dark:text-blue-400 inline-flex items-center gap-1 flex-shrink-0">
              <Icon name="heroicons:arrow-top-right-on-square" class="w-3 h-3" />
              {{ t('tools.updateBranding.openSettings') }}
            </NuxtLink>
          </div>
        </div>
      </Transition>

    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import Spinner from '~/components/Spinner.vue'
import { BRAND_FONTS } from '~/utils/brandFonts'

const toolHeaderExpanded = ref(false)
const { t } = useResponseI18n()

const props = defineProps<{
  toolExecution: {
    tool_name?: string
    status: string
    arguments_json?: any
    result_json?: any
    confirmation?: any
    progress_stage?: string
    review_state?: string
  }
  systemCompletionId?: string
  // Shared conversation (/c/<token>): show state, never the buttons or links.
  readonly?: boolean
}>()

const args = computed<any>(() => props.toolExecution?.arguments_json || {})
const status = computed<string>(() => props.toolExecution?.status || '')
const isRunning = computed(() => ['running', 'in_progress'].includes(status.value))
const reviewState = computed<string>(() => props.toolExecution?.review_state || '')
const readonly = computed(() => !!props.readonly)
const result = computed<any>(() => props.toolExecution?.result_json || {})
const output = computed<any>(() => (result.value?.output && typeof result.value.output === 'object') ? result.value.output : result.value)
const outputStatus = computed<string>(() => output.value?.status || '')
const message = computed<string>(() => output.value?.message || '')
const confirmation = computed<any>(() => props.toolExecution?.confirmation || null)
const progressStage = computed<string>(() => props.toolExecution?.progress_stage || '')

const responded = ref(false)
const responding = ref(false)
const pendingChoice = ref<boolean | null>(null)
const respondError = ref('')

type Phase = 'preparing' | 'confirm' | 'saving' | 'done' | 'unchanged' | 'cancelled' | 'failed'
const phase = computed<Phase>(() => {
  if (isRunning.value) {
    if (!responded.value && confirmation.value?.confirmation_id &&
        ['awaiting_confirmation', 'awaiting_approval'].includes(progressStage.value)) return 'confirm'
    if (reviewState.value === 'pending' && !responded.value) return 'confirm'
    if (responded.value || reviewState.value === 'approved') return 'saving'
    return 'preparing'
  }
  if (outputStatus.value === 'unchanged') return 'unchanged'
  if (output.value?.success) return 'done'
  if (['rejected', 'timed_out'].includes(outputStatus.value)) return 'cancelled'
  return 'failed'
})

const interactive = computed(() => phase.value === 'confirm' && !readonly.value && !!confirmation.value?.confirmation_id)
const isReset = computed<boolean>(() => confirmation.value?.action === 'reset' || outputStatus.value === 'reset' || !!args.value?.reset)
const organizationName = computed<string>(() => confirmation.value?.organization_name || '')
const reason = computed<string>(() => confirmation.value?.reason || args.value?.reason || '')
const changes = computed<any[]>(() => {
  // Once saved, the result says what was actually applied.
  const done = output.value?.changes
  if (Array.isArray(done) && done.length && !isRunning.value) return done
  return confirmation.value?.changes || done || []
})
const proposed = computed<any>(() => (isRunning.value ? confirmation.value?.proposed : output.value?.theme) || confirmation.value?.proposed || {})

// Only a six-digit hex is ever written into a style.
const HEX = /^#[0-9a-f]{6}$/i
const hex = (v: unknown): string | null => (typeof v === 'string' && HEX.test(v) ? v : null)

const swatch = computed(() => {
  const p = proposed.value || {}
  const dark = p.mode === 'dark'
  return {
    page: dark ? (hex(p.background) || '#111827') : '#ffffff',
    ink: dark ? '#f9fafb' : '#111827',
    accent: hex(p.accent) || '#2563eb',
    radius: p.radius === 'sharp' ? '1px' : p.radius === 'round' ? '7px' : '4px',
  }
})

const fontLabel = (key: unknown) => BRAND_FONTS.find(f => f.key === key)?.label || String(key)

function label(field: string): string {
  const [name, locale] = field.split('.')
  const base: Record<string, string> = {
    mode: 'branding.mode.label', accent: 'branding.accent.label', background: 'branding.background.label',
    font: 'branding.font.label', heading_font: 'branding.headingFont.label', radius: 'branding.radius.label',
    tagline: 'branding.tagline.label', show_org_name: 'branding.orgName.label',
    apply_to_artifacts: 'branding.dashboards.label', greeting: 'branding.greeting.label',
    subtitle: 'branding.subtitle.label', footer: 'branding.footer.label', home_picture: 'branding.picture.label',
  }
  const text = base[name] ? t(base[name]) : name
  return locale ? `${text} (${locale})` : text
}

function value(field: string, v: unknown): string {
  const name = field.split('.')[0]
  if (name === 'mode') return t(`branding.mode.${['light', 'dark'].includes(String(v)) ? v : 'system'}`)
  if (name === 'radius') return t(`branding.radius.${['sharp', 'round'].includes(String(v)) ? v : 'default'}`)
  if (name === 'font') return v ? fontLabel(v) : t('branding.font.default')
  if (name === 'heading_font') return v ? fontLabel(v) : t('branding.headingFont.same')
  if (name === 'accent' || name === 'background') return hex(v) || t('branding.presets.default')
  if (typeof v === 'boolean') return v ? t('tools.updateBranding.on') : t('tools.updateBranding.off')
  if (v === null || v === undefined || v === '') return t('tools.updateBranding.none')
  return String(v)
}

const rows = computed(() => (changes.value || []).map((c: any) => {
  const isColor = ['accent', 'background'].includes(String(c.field))
  return {
    field: String(c.field),
    label: label(String(c.field)),
    before: value(String(c.field), c.before),
    after: value(String(c.field), c.after),
    beforeColor: isColor ? hex(c.before) : null,
    afterColor: isColor ? hex(c.after) : null,
  }
}))

// The moment the change is saved, repaint this workspace with it. Only on the
// transition: a card from an old conversation must not refetch on every view.
const { refresh } = useBrandTheme()
watch(phase, (now, before) => {
  if (now === 'done' && before && before !== 'done' && !readonly.value) refresh()
})

const { markConfirmationAnswered } = useToolConfirmations()

async function respond(approved: boolean) {
  const cid = confirmation.value?.confirmation_id
  if (!cid || !props.systemCompletionId || responding.value) return
  responding.value = true
  pendingChoice.value = approved
  respondError.value = ''
  try {
    const { error } = await useMyFetch(`/completions/${props.systemCompletionId}/mcp_tool_confirmations/${cid}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved, remember: false, response: {} }),
    })
    if (error?.value) {
      const code = (error.value as any)?.statusCode
      respondError.value = code === 410 ? t('tools.listSchema.expired') : t('tools.listSchema.respondFailed')
      return
    }
    responded.value = true
    markConfirmationAnswered(cid)
  } catch (e) {
    respondError.value = t('tools.listSchema.respondFailed')
  } finally {
    responding.value = false
    pendingChoice.value = null
  }
}
</script>

<style scoped>
.fade-enter-active, .fade-leave-active { transition: opacity 0.2s ease; }
.fade-enter-from, .fade-leave-to { opacity: 0; }
</style>
