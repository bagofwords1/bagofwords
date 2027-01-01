<template>
  <!-- What needs the person's own sign-in, right under the home page's prompt
       box: their connectors, and per-user connections behind agents they can
       use (named after the connection, never the agent). The plug button's red
       dot is easy to miss, and the AI can't use them until they sign in. Ranked
       by how many agents a sign-in unlocks (the grey count; hover for the
       names). One line: four chips, the rest folded into stacked logos. Hidden
       until the list loads, when nothing needs them, or for a week once they
       press × for this workspace (sooner if something new needs them). -->
  <div v-if="visible" class="w-full my-3 flex items-center gap-2" data-testid="connector-strip">
    <!-- Phone: one chip that opens the whole list. -->
    <div class="sm:hidden">
    <UPopover :popper="listPopper">
      <button
        type="button"
        class="inline-flex items-center gap-2 h-11 ps-2 pe-3 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-sm text-gray-800 dark:text-gray-200"
        data-testid="connector-strip-compact"
      >
        <span class="flex items-center">
          <span
            v-for="(it, i) in pending.slice(0, 3)"
            :key="it.key"
            class="w-6 h-6 rounded-full overflow-hidden bg-white border border-gray-200 dark:border-gray-600 flex items-center justify-center"
            :class="{ '-ms-2': i > 0 }"
            :style="{ zIndex: 3 - i }"
          >
            <DataSourceIcon :type="it.type" :connector-key="it.connector_key" :icon-token="it.icon_token" :icon="it.icon" class="h-3.5 w-3.5 max-w-[14px] object-contain" />
          </span>
        </span>
        {{ $t('connectors.accountsToConnect', { n: pending.length }, pending.length) }}
      </button>
      <template #panel>
        <div class="w-[300px] max-h-[min(360px,50vh)] overflow-y-auto py-1.5 text-start" data-testid="connector-strip-panel">
          <div class="px-3.5 pt-1.5 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('connectors.moreToConnect') }}</div>
          <div v-for="it in pending" :key="it.key" class="flex items-center gap-2.5 ps-3.5 pe-2.5 py-1.5 text-xs text-gray-800 dark:text-gray-200" :data-testid="`connector-strip-row-${it.key}`">
            <DataSourceIcon :type="it.type" :connector-key="it.connector_key" :icon-token="it.icon_token" :icon="it.icon" class="h-4 w-4 max-w-[16px] object-contain shrink-0" />
            <span class="flex-1 min-w-0 flex flex-col">
              <span class="flex items-center gap-1.5 min-w-0"><bdi class="truncate">{{ it.name }}</bdi><span v-if="it.agents.length" :class="countBadge" :aria-label="agentsLabel(it)">{{ it.agents.length }}</span></span>
              <span v-if="it.agents.length" class="truncate text-2xs text-ink-muted" :title="agentNames(it)" aria-hidden="true">{{ agentNames(it) }}</span>
            </span>
            <button type="button" :class="panelButton" :disabled="connectingId === it.target.id" @click="connect(it)">
              <Spinner v-if="connectingId === it.target.id" class="w-3 h-3 animate-spin" />
              {{ actionLabel(it) }}
            </button>
          </div>
        </div>
      </template>
    </UPopover>
    </div>

    <!-- Wider screens: up to four chips, then the rest stacked. Fewer chips
         when they would not fit on one line (long names, longer languages). -->
    <div ref="row" class="hidden sm:flex items-center gap-2 min-w-0">
      <UTooltip
        v-for="it in split.chips"
        :key="it.key"
        :prevent="!it.agents.length"
        :popper="{ placement: 'bottom-start' }"
        :ui="{ base: 'h-auto whitespace-normal max-w-xs py-2 px-3 text-start' }"
      >
        <span
          class="inline-flex items-center gap-1.5 h-9 ps-2 pe-1 rounded-full border bg-white dark:bg-gray-900 text-xs text-gray-800 dark:text-gray-200 whitespace-nowrap"
          :class="it.status === 'offline' ? 'border-red-200 dark:border-red-900' : 'border-gray-200 dark:border-gray-700'"
          :data-testid="`connector-strip-chip-${it.key}`"
        >
          <DataSourceIcon :type="it.type" :connector-key="it.connector_key" :icon-token="it.icon_token" :icon="it.icon" class="h-4 w-4 max-w-[16px] object-contain shrink-0" />
          <bdi>{{ it.name }}</bdi>
          <span v-if="it.agents.length" :class="countBadge" :aria-label="agentsLabel(it)" :data-testid="`connector-strip-count-${it.key}`">{{ it.agents.length }}</span>
          <button type="button" :class="chipButton" :disabled="connectingId === it.target.id" :data-testid="`connector-strip-signin-${it.key}`" @click="connect(it)">
            <Spinner v-if="connectingId === it.target.id" class="w-3 h-3 animate-spin" />
            {{ actionLabel(it) }}
          </button>
        </span>
        <template #text>
          <div class="flex flex-col gap-1" data-testid="connector-strip-agents">
            <span class="text-2xs font-medium uppercase tracking-wide opacity-80">{{ agentsLabel(it, false) }}</span>
            <bdi v-for="a in it.agents" :key="a.id" class="block">{{ a.name }}</bdi>
          </div>
        </template>
      </UTooltip>

      <UPopover v-if="split.rest.length" mode="hover" :popper="listPopper">
        <button
          type="button"
          class="inline-flex items-center gap-2 h-9 ps-1.5 pe-3 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-xs font-medium text-gray-700 dark:text-gray-300"
          :aria-label="$t('connectors.moreToSignIn', { n: split.rest.length }, split.rest.length)"
          data-testid="connector-strip-more"
        >
          <span class="flex items-center">
            <span
              v-for="(it, i) in split.stacked"
              :key="it.key"
              class="w-[26px] h-[26px] rounded-full overflow-hidden bg-white border border-gray-200 dark:border-gray-600 flex items-center justify-center"
              :class="{ '-ms-2': i > 0 }"
              :style="{ zIndex: 3 - i }"
            >
              <DataSourceIcon :type="it.type" :connector-key="it.connector_key" :icon-token="it.icon_token" :icon="it.icon" class="h-4 w-4 max-w-[16px] object-contain" />
            </span>
          </span>
          <span v-if="split.more" class="tabular-nums" dir="ltr">+{{ split.more }}</span>
        </button>
        <template #panel>
          <div class="w-[300px] max-h-[min(360px,50vh)] overflow-y-auto py-1.5 text-start" data-testid="connector-strip-panel">
            <div class="px-3.5 pt-1.5 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('connectors.moreToConnect') }}</div>
            <div v-for="it in split.rest" :key="it.key" class="flex items-center gap-2.5 ps-3.5 pe-2.5 py-1.5 text-xs text-gray-800 dark:text-gray-200" :data-testid="`connector-strip-row-${it.key}`">
              <DataSourceIcon :type="it.type" :connector-key="it.connector_key" :icon-token="it.icon_token" :icon="it.icon" class="h-4 w-4 max-w-[16px] object-contain shrink-0" />
              <span class="flex-1 min-w-0 flex flex-col">
                <span class="flex items-center gap-1.5 min-w-0"><bdi class="truncate">{{ it.name }}</bdi><span v-if="it.agents.length" :class="countBadge" :aria-label="agentsLabel(it)">{{ it.agents.length }}</span></span>
                <span v-if="it.agents.length" class="truncate text-2xs text-ink-muted" :title="agentNames(it)" aria-hidden="true">{{ agentNames(it) }}</span>
              </span>
              <button type="button" :class="panelButton" :disabled="connectingId === it.target.id" @click="connect(it)">
                <Spinner v-if="connectingId === it.target.id" class="w-3 h-3 animate-spin" />
                {{ actionLabel(it) }}
              </button>
            </div>
          </div>
        </template>
      </UPopover>
    </div>

    <span class="flex-1" />
    <UTooltip :text="$t('connectors.notNow')" :popper="{ placement: 'top' }">
      <button
        type="button"
        class="shrink-0 w-8 h-8 rounded-full flex items-center justify-center text-gray-500 hover:text-gray-800 hover:bg-gray-100 dark:text-gray-400 dark:hover:text-gray-100 dark:hover:bg-gray-800"
        :aria-label="$t('connectors.notNow')"
        data-testid="connector-strip-dismiss"
        @click="dismiss"
      >
        <Icon name="heroicons-x-mark" class="w-4 h-4" />
      </button>
    </UTooltip>

    <UserDataSourceCredentialsModal v-model="showCredsModal" :data-source="credsDs" @saved="onCredsSaved" />
  </div>
</template>

<script setup lang="ts">
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import Spinner from '~/components/Spinner.vue'
import UserDataSourceCredentialsModal from '~/components/UserDataSourceCredentialsModal.vue'
import {
  isStripDismissed, parseStripDismissal, splitStrip, stripItems, stripDismissKey, type StripDismissal, type StripItem,
} from '~/utils/connectorSignInStrip'

const { t, locale } = useI18n()
const { load, connectorStatus } = useConnectors()
// The whole list (agents and connectors): connectors come from it, and so do
// the agents a sign-in unlocks.
const { activeAgents } = useActiveAgents()
const { connectingId, startConnect, asCredentialsModalSource } = useDataSourceConnect()
const { organization } = useOrganization()
const { data: session } = useAuth()

const chipButton = 'inline-flex items-center gap-1 h-7 px-2.5 rounded-full bg-blue-50 dark:bg-blue-500/10 text-blue-700 dark:text-blue-300 text-2xs font-semibold hover:bg-blue-100 dark:hover:bg-blue-500/20 disabled:opacity-60'
const panelButton = 'shrink-0 inline-flex items-center gap-1 h-6 px-2.5 rounded-md bg-blue-50 dark:bg-blue-500/10 text-blue-700 dark:text-blue-300 text-2xs font-semibold hover:bg-blue-100 dark:hover:bg-blue-500/20 disabled:opacity-60'

const countBadge = 'shrink-0 inline-flex items-center justify-center min-w-[18px] h-[18px] px-1 rounded-full bg-gray-200 dark:bg-gray-700 text-gray-700 dark:text-gray-200 text-2xs font-semibold tabular-nums'

// Lists always open downward: flipped up on a phone, they slid under the
// prompt box, which sits a layer above the strip so its own menus stay on top.
// Their height is capped and they scroll instead.
const listPopper = { placement: 'bottom-start', locked: true, offsetDistance: 6 }

const actionLabel = (it: StripItem) => (it.status === 'offline' ? t('connectors.statusOffline') : t('connectors.signIn'))
const agentNames = (it: StripItem) => it.agents.map((a) => a.name).join(', ')
// "Unlocks 3 agents", and for screen readers the names as well.
function agentsLabel(it: StripItem, withNames = true) {
  const n = it.agents.length
  const label = t('connectors.unlocksAgents', { n }, n)
  return withNames ? `${label}: ${agentNames(it)}` : label
}

const pending = computed(() => stripItems(activeAgents.value, connectorStatus))
// Up to four chips, fewer when the row would overflow and run under the ×.
const MAX_CHIPS = 4
const chipCount = ref(MAX_CHIPS)
const split = computed(() => splitStrip(pending.value, chipCount.value))
const row = ref<HTMLElement | null>(null)

// × hides the strip for this person in this workspace (this browser) for a
// week, or until something not listed then needs a sign-in.
const dismissKey = computed(() => stripDismissKey(
  organization.value?.id, (session.value as { id?: string } | null)?.id))
const dismissal = ref<StripDismissal | null>(null)
watch(dismissKey, (key) => {
  try { dismissal.value = key ? parseStripDismissal(localStorage.getItem(key)) : null } catch { dismissal.value = null }
}, { immediate: true })
const dismissed = computed(() => isStripDismissed(dismissal.value, pending.value))
function dismiss() {
  dismissal.value = { at: Date.now(), keys: pending.value.map((it) => it.key) }
  try { if (dismissKey.value) localStorage.setItem(dismissKey.value, JSON.stringify(dismissal.value)) } catch {}
}

const loaded = ref(false)
const visible = computed(() => loaded.value && !dismissed.value && pending.value.length > 0)

async function fitChips() {
  chipCount.value = MAX_CHIPS
  await nextTick()
  while (row.value && chipCount.value > 1 && row.value.scrollWidth > row.value.clientWidth + 1) {
    chipCount.value--
    await nextTick()
  }
}
watch([pending, () => locale.value], () => { if (visible.value) fitChips() }, { flush: 'post' })
watch(visible, (v) => { if (v) fitChips() }, { flush: 'post' })
let resizeObserver: ResizeObserver | null = null
watch(row, (el, _, onCleanup) => {
  if (!el || typeof ResizeObserver === 'undefined') return
  // The row's own width changes as chips move into the stack; watch its parent.
  const target = el.parentElement || el
  let width = target.clientWidth
  resizeObserver = new ResizeObserver(() => {
    if (target.clientWidth !== width) { width = target.clientWidth; fitChips() }
  })
  resizeObserver.observe(target)
  onCleanup(() => { resizeObserver?.disconnect(); resizeObserver = null })
})

// Same flow as the connectors menu: an OAuth-only sign-in redirects; anything
// else (a password, or reconnecting an offline one) opens the credentials modal.
const showCredsModal = ref(false)
const credsDs = ref<any>(null)
async function connect(it: StripItem) {
  const openModal = it.status === 'offline' ? true : await startConnect(it.target)
  if (!openModal) return
  credsDs.value = asCredentialsModalSource(it.target)
  showCredsModal.value = true
}
async function onCredsSaved() {
  showCredsModal.value = false
  await load({ force: true })
}

onMounted(async () => {
  try { await load() } finally { loaded.value = true }
})
</script>
