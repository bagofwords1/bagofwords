<template>
  <span class="contents">
    <!-- Inline: the Harness row of the composer's compact "more" menu, whose
         list opens beside the menu (or in place on a phone). Connectors have
         their own row there (ConnectorsMenu). -->
    <template v-if="inline">
        <button
            v-if="showHarness"
            type="button"
            data-testid="harness-row"
            aria-haspopup="menu"
            :aria-expanded="expanded"
            class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70"
            @click="emit('update:expanded', !expanded)"
        >
            <Icon name="heroicons-adjustments-horizontal" class="w-4 h-4 flex-shrink-0 text-gray-500 dark:text-gray-400" />
            <span class="flex-1 text-start">{{ $t('harnesses.picker.title') }}</span>
            <span class="max-w-[45%] truncate text-ink-muted" data-testid="harness-row-current">{{ currentLabel }}</span>
            <ComposerSubmenuChevron :side="side" :expanded="expanded" />
        </button>
        <ComposerSubmenu v-if="showHarness && expanded" :side="side" data-testid="harness-picker-panel">
            <HarnessOptionList
                :model-value="modelValue"
                :automatic="automatic"
                :default-name="defaultName"
                :default-option="defaultOption"
                :others="others"
                :on-default="onDefault"
                :can-create="canCreate"
                @choose="choose"
                @edit="(id) => edit(id, () => emit('done'))"
            />
        </ComposerSubmenu>
    </template>
    <!-- One menu for what a conversation runs with: the person's connectors
         (switch each on or off, sign in) and, one level down, its harness.
         Hidden when there is neither a connector to reach nor a harness to
         choose. -->
    <UPopover
        v-else-if="showHarness || connectors.length"
        v-model:open="menuOpen"
        :popper="{ strategy: 'absolute', placement: 'bottom-start', offset: [0, 8] }"
        :ui="{ base: 'overflow-visible focus:outline-none relative' }"
    >
        <UTooltip :text="tooltip" :popper="{ strategy: 'fixed', placement: 'bottom-start' }">
            <!-- Icon only: the harness in use is named in the tooltip and on
                 the menu's Harness row, not in the toolbar. -->
            <button
                type="button"
                data-testid="prompt-setup-button"
                :aria-label="tooltip"
                class="relative inline-flex items-center text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800 rounded-md p-2 text-xs"
            >
                <Icon name="heroicons-adjustments-horizontal" class="w-4 h-4 flex-shrink-0" />
                <span
                    v-if="needsSignInCount"
                    class="absolute top-1 end-1 w-1.5 h-1.5 rounded-full bg-red-500"
                    :title="$t('connectors.needsSignIn', { n: needsSignInCount }, needsSignInCount)"
                />
            </button>
        </UTooltip>
        <template #panel="{ close }">
            <div class="w-[280px] py-1 text-xs text-start" data-testid="prompt-setup-panel">
                <!-- Connectors: any number, each on or off -->
                <template v-if="connectors.length">
                    <div class="px-3 pt-2 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">
                        {{ $t('connectors.title') }}
                    </div>
                    <div data-testid="connectors-panel">
                        <ConnectorsList :connectors="connectors" @browse="close(); showBrowse = true" @credentials="openCredentials" />
                    </div>
                </template>

                <!-- Harness: one row that opens the list beside the menu -->
                <div
                    v-if="showHarness"
                    class="relative px-1"
                    :class="{ 'mt-1 pt-1 border-t border-line-subtle': connectors.length }"
                    @mouseenter="harnessOpen = true"
                    @mouseleave="harnessOpen = false"
                >
                    <button
                        type="button"
                        v-if="!training"
                        data-testid="harness-row"
                        aria-haspopup="menu"
                        :aria-expanded="harnessOpen"
                        class="w-full flex items-center gap-2 px-2 py-1.5 rounded-md text-start text-gray-700 dark:text-gray-300 hover:bg-surface-subtle"
                        :class="{ 'bg-surface-subtle': harnessOpen }"
                        @click="harnessOpen = !harnessOpen"
                    >
                        <Icon name="heroicons-adjustments-horizontal" class="w-4 h-4 flex-shrink-0 text-ink-muted" />
                        <span class="flex-1">{{ $t('harnesses.picker.title') }}</span>
                        <span class="max-w-[45%] truncate text-ink-muted" data-testid="harness-row-current">{{ currentLabel }}</span>
                        <Icon name="heroicons-chevron-right" class="w-3.5 h-3.5 flex-shrink-0 text-ink-muted rtl:rotate-180" />
                    </button>

                    <div v-if="training" class="px-3 py-2 text-xs font-medium text-ink-muted">{{ $t('harnesses.picker.title') }}</div>
                    <div
                        v-if="training || harnessOpen"
                        role="menu"
                        data-testid="harness-picker-panel"
                        :class="training ? 'max-h-64 overflow-y-auto' : 'absolute z-popover top-0 start-full w-64 ps-1'"
                    >
                        <HarnessOptionList
                            :class="training ? 'px-1 pb-1' : 'rounded-lg border border-line bg-surface-elevated shadow-lg p-1'"
                            :model-value="modelValue"
                            :automatic="automatic"
                            :default-name="defaultName"
                            :default-option="defaultOption"
                            :others="others"
                            :on-default="onDefault"
                            :can-create="canCreate"
                            @choose="choose"
                            @edit="(id) => edit(id, close)"
                        />
                    </div>
                </div>
            </div>
        </template>
    </UPopover>
    <HarnessQuickEdit v-if="editorMounted" v-model="editorOpen" :harness-id="editing" :can-create="canCreate" @saved="onSaved" />
    <template v-if="!inline">
        <BrowseConnectorsModal v-model="showBrowse" @changed="loadConnectors({ force: true })" />
        <UserDataSourceCredentialsModal v-model="showCredsModal" :data-source="credsDs" @saved="onCredsSaved" />
    </template>
  </span>
</template>

<script setup lang="ts">
// `modelValue` is the conversation's explicit pick ('' = Automatic: the
// harness of the selected agents, else the organization's default, else the
// organization's own settings). The list is what this person may run with
// for the selected agents; the server checks the pick again on save and on
// every run, so this component never decides access.
//
// The connectors half is the list the toolbar's connectors menu showed: the
// person's own accounts and tools, each switched on or off for chat.
import HarnessQuickEdit from '~/components/harness/HarnessQuickEdit.vue'
import ConnectorsList from '~/components/connectors/ConnectorsList.vue'
import BrowseConnectorsModal from '~/components/connectors/BrowseConnectorsModal.vue'
import UserDataSourceCredentialsModal from '~/components/UserDataSourceCredentialsModal.vue'
import HarnessOptionList, { type HarnessOption } from '~/components/harness/HarnessOptionList.vue'
import ComposerSubmenu, { type SubmenuSide } from '~/components/prompt/ComposerSubmenu.vue'
import ComposerSubmenuChevron from '~/components/prompt/ComposerSubmenuChevron.vue'

// inline: render as the Harness row of the composer's compact "more" menu
// (see ConnectorsMenu for the same split) instead of a toolbar button +
// popover. `side` is where its list opens; `done` asks that menu to close;
// `update:visible` tells it whether there is a row at all.
const props = withDefaults(defineProps<{
    modelValue: string
    dataSourceIds: string[]
    training?: boolean
    inline?: boolean
    expanded?: boolean
    side?: SubmenuSide
}>(), { training: false, inline: false, expanded: false, side: 'inline' })
const emit = defineEmits<{
    (e: 'update:modelValue', value: string): void
    (e: 'pick', value: string): void
    (e: 'update:expanded', value: boolean): void
    (e: 'update:visible', value: boolean): void
    (e: 'done'): void
}>()

const { t } = useI18n()
const options = ref<HarnessOption[]>([])
const automatic = ref<HarnessOption | null>(null)
const canCreate = ref(false)

// The quick edit: mounted on first use, so the prompt box pays nothing for it.
const editorMounted = ref(false)
const editorOpen = ref(false)
const editing = ref('')
function edit(id: string, close: () => void) {
    close()
    editing.value = id
    editorMounted.value = true
    editorOpen.value = true
}
async function onSaved(id: string) {
    await load()
    // A new harness (or a copy) is what the person wants to run with next.
    if (id && id !== props.modelValue && options.value.some(o => o.id === id)) {
        emit('update:modelValue', id)
        emit('pick', id)
    }
}

const selected = computed(() => options.value.find(o => o.id === props.modelValue) || null)
// The harness that applies with no pick: the agents' own, else the
// organization default (the organization's AI settings).
const defaultName = computed(() => automatic.value?.name || t('harnesses.orgDefault.name'))
// It is also in the list when the person may pick it; shown once, as the default.
const defaultOption = computed(() => options.value.find(o => o.id === automatic.value?.id) || null)
const others = computed(() => options.value.filter(o => o.id !== automatic.value?.id))
const onDefault = computed(() => !props.modelValue || props.modelValue === automatic.value?.id)
// What the Harness row shows: the harness in use.
const currentLabel = computed(() => (onDefault.value ? defaultName.value : selected.value?.name || defaultName.value))
// The row is there when there is something to do in it: a harness other than
// the one that already applies on its own to pick, a pick to undo, or, for
// someone who may create harnesses, "New harness" (otherwise their first one
// could only be made in Admin > Harnesses). Someone whose only harness is the
// default and who cannot create one has nothing to do here, so no row.
const showHarness = computed(() =>
    !!props.training || !!props.modelValue || canCreate.value || options.value.some(o => o.id !== automatic.value?.id))
const harnessOpen = ref(false)
watch(showHarness, (v) => emit('update:visible', v), { immediate: true })
// Refresh when the row opens, as the popover does when it opens.
watch(() => props.expanded, (v) => { if (v && props.inline) load() })
const tooltip = computed(() =>
    selected.value && !onDefault.value ? t('harnesses.picker.tooltip', { name: selected.value.name }) : t('harnesses.picker.menuTitle'))

// ── connectors ──────────────────────────────────────────────────────────────
const { connectors, load: loadConnectors, connectorStatus } = useConnectors()
const { asCredentialsModalSource } = useDataSourceConnect()
const menuOpen = ref(false)
const showBrowse = ref(false)
const showCredsModal = ref(false)
const credsDs = ref<any>(null)
const needsSignInCount = computed(() =>
    connectors.value.filter((ds: any) => ['sign_in', 'offline'].includes(connectorStatus(ds))).length)
// Refresh on open so a sign-in or sign-out elsewhere shows here.
watch(menuOpen, (open) => {
    if (open) { loadConnectors(); load() } else harnessOpen.value = false
})
function openCredentials(ds: any) {
    credsDs.value = asCredentialsModalSource(ds)
    showCredsModal.value = true
}
async function onCredsSaved() {
    showCredsModal.value = false
    await loadConnectors({ force: true })
}

let seq = 0
async function load() {
    const mine = ++seq
    const query = (props.dataSourceIds || []).map(id => `data_source_ids=${encodeURIComponent(id)}`).join('&')
    try {
        const { data, error } = await useMyFetch(`/harnesses/available${query ? '?' + query : ''}`, { method: 'GET' })
        if (mine !== seq || error.value) return
        const payload = (data.value || {}) as { items?: HarnessOption[]; automatic?: HarnessOption | null; can_create?: boolean }
        options.value = payload.items || []
        automatic.value = payload.automatic || null
        canCreate.value = !!payload.can_create
        // A pick that no longer fits the selected agents falls back to Automatic.
        if (props.modelValue && !options.value.some(o => o.id === props.modelValue)) {
            emit('update:modelValue', '')
            emit('pick', '')
        }
    } catch {
        // No harness list: the chip stays hidden and runs use the automatic one.
    }
}

// The menu stays open after a pick: a harness and connectors are set together.
function choose(id: string) {
    if (id === props.modelValue) return
    emit('update:modelValue', id)
    emit('pick', id)
}

watch(() => (props.dataSourceIds || []).slice().sort().join(','), load)
onMounted(() => { load(); if (!props.inline) loadConnectors() })
defineExpose({ reload: load })
</script>
