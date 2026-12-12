<template>
  <!-- The person's connectors that need their sign-in, right under the home
       page's prompt box: the plug button's red dot is easy to miss, and the AI
       can't use a connector until they sign in. One line: four chips, the rest
       folded into stacked logos. Hidden until the list loads, when nothing
       needs them, or once they press × for this workspace. -->
  <div v-if="visible" class="w-full mt-3 flex items-center gap-2" data-testid="connector-strip">
    <!-- Phone: one chip that opens the whole list. -->
    <div class="sm:hidden">
    <UPopover :popper="{ placement: 'bottom-start', offset: [0, 6] }">
      <button
        type="button"
        class="inline-flex items-center gap-2 h-11 ps-2 pe-3 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-sm text-gray-800 dark:text-gray-200"
        data-testid="connector-strip-compact"
      >
        <span class="flex items-center">
          <span
            v-for="(ds, i) in pending.slice(0, 3)"
            :key="ds.id"
            class="w-6 h-6 rounded-full overflow-hidden bg-white border border-gray-200 dark:border-gray-600 flex items-center justify-center"
            :class="{ '-ms-2': i > 0 }"
            :style="{ zIndex: 3 - i }"
          >
            <DataSourceIcon :type="ds.type" :connector-key="ds.connector_key" :icon-token="ds.icon_token" :icon="ds.icon" class="h-3.5 w-3.5 max-w-[14px] object-contain" />
          </span>
        </span>
        {{ $t('connectors.accountsToConnect', { n: pending.length }, pending.length) }}
      </button>
      <template #panel>
        <div class="w-[268px] py-1.5 text-start" data-testid="connector-strip-panel">
          <div class="px-3.5 pt-1.5 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('connectors.moreToConnect') }}</div>
          <div v-for="ds in pending" :key="ds.id" class="flex items-center gap-2.5 ps-3.5 pe-2.5 py-1.5 text-xs text-gray-800 dark:text-gray-200">
            <DataSourceIcon :type="ds.type" :connector-key="ds.connector_key" :icon-token="ds.icon_token" :icon="ds.icon" class="h-4 w-4 max-w-[16px] object-contain shrink-0" />
            <span class="flex-1 min-w-0 truncate"><bdi>{{ ds.name }}</bdi></span>
            <button type="button" :class="panelButton" :disabled="connectingId === ds.id" @click="connect(ds)">
              <Spinner v-if="connectingId === ds.id" class="w-3 h-3 animate-spin" />
              {{ actionLabel(ds) }}
            </button>
          </div>
        </div>
      </template>
    </UPopover>
    </div>

    <!-- Wider screens: four chips, then the rest stacked. -->
    <div class="hidden sm:flex items-center gap-2 min-w-0">
      <span
        v-for="ds in split.chips"
        :key="ds.id"
        class="inline-flex items-center gap-2 h-9 ps-2.5 pe-1 rounded-full border bg-white dark:bg-gray-900 text-xs text-gray-800 dark:text-gray-200 whitespace-nowrap"
        :class="statusOf(ds) === 'offline' ? 'border-red-200 dark:border-red-900' : 'border-gray-200 dark:border-gray-700'"
        :data-testid="`connector-strip-chip-${ds.id}`"
      >
        <DataSourceIcon :type="ds.type" :connector-key="ds.connector_key" :icon-token="ds.icon_token" :icon="ds.icon" class="h-4 w-4 max-w-[16px] object-contain shrink-0" />
        <bdi>{{ ds.name }}</bdi>
        <button type="button" :class="chipButton" :disabled="connectingId === ds.id" :data-testid="`connector-strip-signin-${ds.id}`" @click="connect(ds)">
          <Spinner v-if="connectingId === ds.id" class="w-3 h-3 animate-spin" />
          {{ actionLabel(ds) }}
        </button>
      </span>

      <UPopover v-if="split.rest.length" mode="hover" :popper="{ placement: 'bottom-start', offset: [0, 6] }">
        <button
          type="button"
          class="inline-flex items-center gap-2 h-9 ps-1.5 pe-3 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-xs font-medium text-gray-700 dark:text-gray-300"
          :aria-label="$t('connectors.moreToSignIn', { n: split.rest.length }, split.rest.length)"
          data-testid="connector-strip-more"
        >
          <span class="flex items-center">
            <span
              v-for="(ds, i) in split.stacked"
              :key="ds.id"
              class="w-[26px] h-[26px] rounded-full overflow-hidden bg-white border border-gray-200 dark:border-gray-600 flex items-center justify-center"
              :class="{ '-ms-2': i > 0 }"
              :style="{ zIndex: 3 - i }"
            >
              <DataSourceIcon :type="ds.type" :connector-key="ds.connector_key" :icon-token="ds.icon_token" :icon="ds.icon" class="h-4 w-4 max-w-[16px] object-contain" />
            </span>
          </span>
          <span v-if="split.more" class="tabular-nums">+{{ split.more }}</span>
        </button>
        <template #panel>
          <div class="w-[268px] py-1.5 text-start" data-testid="connector-strip-panel">
            <div class="px-3.5 pt-1.5 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('connectors.moreToConnect') }}</div>
            <div v-for="ds in split.rest" :key="ds.id" class="flex items-center gap-2.5 ps-3.5 pe-2.5 py-1.5 text-xs text-gray-800 dark:text-gray-200">
              <DataSourceIcon :type="ds.type" :connector-key="ds.connector_key" :icon-token="ds.icon_token" :icon="ds.icon" class="h-4 w-4 max-w-[16px] object-contain shrink-0" />
              <span class="flex-1 min-w-0 truncate"><bdi>{{ ds.name }}</bdi></span>
              <button type="button" :class="panelButton" :disabled="connectingId === ds.id" @click="connect(ds)">
                <Spinner v-if="connectingId === ds.id" class="w-3 h-3 animate-spin" />
                {{ actionLabel(ds) }}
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
import { splitStrip, stripConnectors, stripDismissKey } from '~/utils/connectorSignInStrip'

const { t } = useI18n()
const { connectors, load, connectorStatus } = useConnectors()
const { connectingId, startConnect, asCredentialsModalSource } = useDataSourceConnect()
const { organization } = useOrganization()
const { data: session } = useAuth()

const chipButton = 'inline-flex items-center gap-1 h-7 px-3 rounded-full bg-blue-50 dark:bg-blue-500/10 text-blue-700 dark:text-blue-300 text-2xs font-semibold hover:bg-blue-100 dark:hover:bg-blue-500/20 disabled:opacity-60'
const panelButton = 'shrink-0 inline-flex items-center gap-1 h-6 px-2.5 rounded-md bg-blue-50 dark:bg-blue-500/10 text-blue-700 dark:text-blue-300 text-2xs font-semibold hover:bg-blue-100 dark:hover:bg-blue-500/20 disabled:opacity-60'

const statusOf = (ds: any) => connectorStatus(ds)
const actionLabel = (ds: any) => (statusOf(ds) === 'offline' ? t('connectors.statusOffline') : t('connectors.signIn'))

const pending = computed(() => stripConnectors(connectors.value, statusOf))
const split = computed(() => splitStrip(pending.value))

// × hides the strip for this person in this workspace (this browser).
const dismissKey = computed(() => stripDismissKey(
  organization.value?.id, (session.value as { id?: string } | null)?.id))
const dismissed = ref(false)
watch(dismissKey, (key) => {
  try { dismissed.value = !!key && localStorage.getItem(key) === '1' } catch { dismissed.value = false }
}, { immediate: true })
function dismiss() {
  dismissed.value = true
  try { if (dismissKey.value) localStorage.setItem(dismissKey.value, '1') } catch {}
}

const loaded = ref(false)
const visible = computed(() => loaded.value && !dismissed.value && pending.value.length > 0)

// Same flow as the connectors menu: an OAuth-only sign-in redirects; anything
// else (a password, or reconnecting an offline one) opens the credentials modal.
const showCredsModal = ref(false)
const credsDs = ref<any>(null)
async function connect(ds: any) {
  const openModal = statusOf(ds) === 'offline' ? true : await startConnect(ds)
  if (!openModal) return
  credsDs.value = asCredentialsModalSource(ds)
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
