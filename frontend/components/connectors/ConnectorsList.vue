<template>
  <!-- The connectors rows + "Browse" footer. Shared by the toolbar popover
       (ConnectorsMenu) and the composer's compact "more" menu. Modals stay
       with the parent so they outlive a closing menu. -->
  <div data-testid="connectors-list">
    <ul class="max-h-72 overflow-y-auto">
      <li
        v-for="ds in connectors"
        :key="ds.id"
        class="flex items-center gap-2 px-3 py-1.5 hover:bg-gray-50 dark:hover:bg-gray-800/70"
        :data-testid="`connector-row-${ds.id}`"
      >
        <DataSourceIcon :type="ds.type" :connector-key="ds.connector_key" :icon-token="ds.icon_token" :icon="ds.icon" class="h-4 w-4 shrink-0" :class="{ 'opacity-50': isOff(ds) }" />
        <span class="flex-1 min-w-0 truncate text-gray-800 dark:text-gray-200" :class="{ 'opacity-50': isOff(ds) }"><bdi>{{ ds.name }}</bdi></span>
        <button
          v-if="statusOf(ds) === 'sign_in'"
          type="button"
          class="shrink-0 inline-flex items-center gap-1 h-6 px-2 rounded-md bg-blue-50 dark:bg-blue-500/10 text-blue-600 dark:text-blue-400 text-2xs font-medium hover:bg-blue-100 disabled:opacity-50"
          :disabled="connectingId === ds.id"
          :data-testid="`connector-signin-${ds.id}`"
          @click="connect(ds)"
        >
          <Spinner v-if="connectingId === ds.id" class="w-3 h-3 animate-spin" />
          {{ $t('connectors.signIn') }}
        </button>
        <template v-else>
          <span class="shrink-0 inline-flex items-center gap-1.5 text-2xs text-ink-muted" :title="statusLabel(ds)">
            <span class="w-2 h-2 rounded-full" :class="statusOf(ds) === 'offline' ? 'bg-red-500' : 'bg-green-500'" />
            {{ statusLabel(ds) }}
          </span>
          <!-- Chat on/off — only for the person's OWN connectors (the backend
               enforces the choice only on those). Keeps sign-in separate. -->
          <UToggle
            v-if="canToggle(ds)"
            size="xs"
            :model-value="ds.chat_enabled !== false"
            :aria-label="(ds.chat_enabled !== false ? $t('connectors.disableForChat') : $t('connectors.enableForChat'))"
            :title="(ds.chat_enabled !== false ? $t('connectors.enabledHint') : $t('connectors.disabledHint'))"
            :data-testid="`connector-toggle-${ds.id}`"
            @update:model-value="(v) => setChatEnabled(ds, v)"
          />
        </template>
      </li>
    </ul>
    <div class="mt-1 border-t border-gray-100 dark:border-gray-800 pt-1">
      <button
        type="button"
        class="w-full flex items-center gap-2 px-3 py-1.5 text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800/70"
        data-testid="connectors-browse"
        @click="emit('browse')"
      >
        <Icon name="heroicons-squares-2x2" class="w-4 h-4 text-ink-muted" />
        {{ $t('connectors.browse') }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import Spinner from '~/components/Spinner.vue'

// The rows come from the parent menu, which loads them (and refreshes them on
// open): a useConnectors() of this component's own would never be loaded.
const props = defineProps<{ connectors: any[] }>()
const emit = defineEmits<{ (e: 'browse'): void, (e: 'credentials', ds: any): void }>()
const { t } = useI18n()
const { connectorStatus, setChatEnabled } = useConnectors()
const connectors = computed(() => props.connectors || [])
const { connectingId, startConnect } = useDataSourceConnect()

const statusOf = (ds: any) => connectorStatus(ds)

// The chat toggle applies only to the person's OWN connectors. The backend is
// the single source of truth for "personal": it sends `chat_enabled` (true/false)
// only for personal connectors and null for everything else, using the same
// predicate the run-time filter uses. So we show the toggle only when the backend
// marked it (chat_enabled != null) AND the connector is in a usable state. A
// 'shared' connector shows status only; 'sign_in' shows the Connect button.
const TOGGLEABLE = ['connected', 'service_account', 'offline']
const canToggle = (ds: any) => ds?.chat_enabled != null && TOGGLEABLE.includes(statusOf(ds))
// True when a toggleable connector is currently switched off (visual dimming).
const isOff = (ds: any) => canToggle(ds) && ds.chat_enabled === false

function statusLabel(ds: any): string {
  switch (statusOf(ds)) {
    case 'connected': return t('connectors.statusConnected')
    case 'shared': return t('connectors.statusShared')
    case 'service_account': return t('connectors.statusServiceAccount')
    case 'offline': return t('connectors.statusOffline')
    default: return t('connectors.signIn')
  }
}

async function connect(ds: any) {
  const openModal = await startConnect(ds)
  if (!openModal) return // OAuth redirect in progress
  emit('credentials', ds)
}
</script>
