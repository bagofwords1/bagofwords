<template>
  <!-- Only shown when the user can reach at least one connector (signed in or not). -->
  <div v-if="connectors.length" :class="inline ? 'block' : 'inline-block relative'" data-testid="connectors-menu">
    <!-- Inline: a row of the composer's compact "more" menu that opens the
         same list beside the menu, or in place on a phone (`side`). -->
    <template v-if="inline">
      <button
        type="button"
        class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70"
        data-testid="connectors-trigger"
        :aria-expanded="expanded"
        @click="emit('update:expanded', !expanded)"
      >
        <span class="relative">
          <PlugIcon class="h-4 w-4 text-gray-500 dark:text-gray-400" />
          <span v-if="needsSignInCount" class="absolute -top-0.5 -end-0.5 w-1.5 h-1.5 rounded-full bg-red-500" />
        </span>
        <span class="flex-1 text-start">{{ $t('connectors.title') }}</span>
        <span v-if="connectedCount" class="text-ink-muted tabular-nums" data-testid="connectors-count">{{ connectedCount }}</span>
        <ComposerSubmenuChevron :side="side" :expanded="expanded" />
      </button>
      <ComposerSubmenu v-if="expanded" :side="side" flyout-class="py-1" data-testid="connectors-panel">
        <ConnectorsList :connectors="connectors" @browse="emit('done'); showBrowse = true" @credentials="(ds) => { emit('done'); openCredentials(ds) }" />
      </ComposerSubmenu>
    </template>
    <UPopover v-else v-model:open="menuOpen" :popper="{ strategy: 'absolute', placement: 'bottom-start', offset: [0, 8] }">
      <UTooltip :text="$t('connectors.title')" :popper="{ strategy: 'fixed', placement: 'bottom-start' }">
        <button
          type="button"
          class="relative inline-flex items-center text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800 rounded-md p-2 text-xs"
          data-testid="connectors-trigger"
          :aria-label="$t('connectors.title')"
        >
          <PlugIcon class="h-4 w-4" />
          <span v-if="connectedCount" class="ms-1 text-xs tabular-nums" data-testid="connectors-count">{{ connectedCount }}</span>
          <span
            v-if="needsSignInCount"
            class="absolute top-1 end-1 w-1.5 h-1.5 rounded-full bg-red-500"
            :title="$t('connectors.needsSignIn', { n: needsSignInCount }, needsSignInCount)"
          />
        </button>
      </UTooltip>
      <template #panel="{ close }">
        <div class="text-xs text-start w-[280px] rounded-xl py-1" data-testid="connectors-panel">
          <div class="px-3 pt-2 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('connectors.title') }}</div>
          <ConnectorsList :connectors="connectors" @browse="close(); menuOpen = false; showBrowse = true" @credentials="openCredentials" />
        </div>
      </template>
    </UPopover>

    <BrowseConnectorsModal v-model="showBrowse" @changed="load({ force: true })" />
    <UserDataSourceCredentialsModal v-model="showCredsModal" :data-source="credsDs" @saved="onCredsSaved" />
  </div>
</template>

<script setup lang="ts">
import ConnectorsList from '~/components/connectors/ConnectorsList.vue'
import UserDataSourceCredentialsModal from '~/components/UserDataSourceCredentialsModal.vue'
import PlugIcon from '~/components/icons/PlugIcon.vue'
import BrowseConnectorsModal from '~/components/connectors/BrowseConnectorsModal.vue'
import ComposerSubmenu, { type SubmenuSide } from '~/components/prompt/ComposerSubmenu.vue'
import ComposerSubmenuChevron from '~/components/prompt/ComposerSubmenuChevron.vue'

// inline: render as an expandable row (the composer's compact "more" menu)
// instead of a toolbar button + popover. `done` asks that menu to close.
// `side` is where the list opens (see ComposerSubmenu).
const props = withDefaults(defineProps<{ inline?: boolean, expanded?: boolean, side?: SubmenuSide }>(), { inline: false, expanded: false, side: 'inline' })
const emit = defineEmits<{ (e: 'update:expanded', v: boolean): void, (e: 'done'): void, (e: 'update:count', n: number): void }>()
const { connectors, load, connectorStatus } = useConnectors()
const { asCredentialsModalSource } = useDataSourceConnect()

const showBrowse = ref(false)
const menuOpen = ref(false)
// Refresh on open so a sign-in/out elsewhere (or in another tab) shows here.
watch(menuOpen, (v) => { if (v) load() })
watch(() => props.expanded, (v) => { if (v) load() })
const showCredsModal = ref(false)
const credsDs = ref<any>(null)

const statusOf = (ds: any) => connectorStatus(ds)
watch(() => connectors.value.length, (n) => emit('update:count', n), { immediate: true })
const connectedCount = computed(() => connectors.value.filter((ds) => ['connected', 'shared', 'service_account'].includes(statusOf(ds))).length)
const needsSignInCount = computed(() => connectors.value.filter((ds) => ['sign_in', 'offline'].includes(statusOf(ds))).length)

function openCredentials(ds: any) {
  credsDs.value = asCredentialsModalSource(ds)
  showCredsModal.value = true
}

async function onCredsSaved() {
  showCredsModal.value = false
  await load({ force: true })
}

onMounted(() => load())
</script>
