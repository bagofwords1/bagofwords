<template>
  <span class="contents">
    <!-- One menu for what a conversation runs with: its harness (pick one) and
         the person's connectors (switch each on or off, sign in). Hidden when
         there is neither a harness to pick nor a connector to reach. -->
    <UPopover
        v-if="options.length || canCreate || connectors.length"
        v-model:open="menuOpen"
        :popper="{ strategy: 'absolute', placement: 'bottom-start', offset: [0, 8] }"
    >
        <UTooltip :text="tooltip" :popper="{ strategy: 'fixed', placement: 'bottom-start' }">
            <button
                type="button"
                data-testid="prompt-setup-button"
                :aria-label="tooltip"
                class="relative inline-flex items-center text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800 rounded-md p-2 text-xs max-w-[200px]"
            >
                <Icon name="heroicons-adjustments-horizontal" class="w-4 h-4 flex-shrink-0" />
                <!-- Named only when the conversation runs with a harness. -->
                <span v-if="harnessName && !compact" class="ms-1 truncate" data-testid="prompt-setup-harness">{{ harnessName }}</span>
                <span
                    v-if="needsSignInCount"
                    class="absolute top-1 end-1 w-1.5 h-1.5 rounded-full bg-red-500"
                    :title="$t('connectors.needsSignIn', { n: needsSignInCount }, needsSignInCount)"
                />
            </button>
        </UTooltip>
        <template #panel="{ close }">
            <div class="w-[300px] py-1 text-xs text-start" data-testid="prompt-setup-panel">
                <!-- Harness: one at a time -->
                <template v-if="options.length || canCreate">
                    <div class="px-3 pt-2 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">
                        {{ $t('harnesses.picker.title') }}
                    </div>
                    <div class="px-1" data-testid="harness-picker-panel">
                        <button
                            type="button"
                            role="menuitemradio"
                            :aria-checked="!modelValue"
                            data-testid="harness-option-auto"
                            class="w-full flex items-start gap-2 px-2 py-1.5 rounded-md text-start hover:bg-surface-subtle"
                            @click="choose('')"
                        >
                            <Icon name="heroicons-check" class="w-4 h-4 mt-0.5 flex-shrink-0 text-ink" :class="{ invisible: !!modelValue }" />
                            <span class="min-w-0">
                                <span class="block text-xs font-medium text-ink">{{ $t('harnesses.picker.automatic') }}</span>
                                <span class="block text-2xs text-ink-muted truncate">{{ automaticHint }}</span>
                            </span>
                        </button>
                        <div v-for="option in options" :key="option.id" class="flex items-stretch rounded-md hover:bg-surface-subtle">
                            <button
                                type="button"
                                role="menuitemradio"
                                :aria-checked="modelValue === option.id"
                                :data-testid="`harness-option-${option.id}`"
                                class="flex-1 min-w-0 flex items-start gap-2 px-2 py-1.5 text-start"
                                @click="choose(option.id)"
                            >
                                <Icon name="heroicons-check" class="w-4 h-4 mt-0.5 flex-shrink-0 text-ink" :class="{ invisible: modelValue !== option.id }" />
                                <span class="min-w-0">
                                    <span class="block text-xs font-medium text-ink truncate">{{ option.name }}</span>
                                    <span v-if="option.description" class="block text-2xs text-ink-muted truncate">{{ option.description }}</span>
                                </span>
                            </button>
                            <!-- Whoever can edit it adjusts it from here. -->
                            <UTooltip v-if="option.can_manage" :text="$t('harnesses.quick.edit')" :popper="{ strategy: 'fixed', placement: 'top' }">
                                <button
                                    type="button"
                                    :data-testid="`harness-edit-${option.id}`"
                                    :aria-label="$t('harnesses.quick.editNamed', { name: option.name })"
                                    class="h-full px-2 text-ink-muted hover:text-ink rounded-md"
                                    @click="edit(option.id, close)"
                                >
                                    <Icon name="heroicons-pencil-square" class="w-4 h-4" />
                                </button>
                            </UTooltip>
                        </div>
                        <button
                            v-if="canCreate"
                            type="button"
                            data-testid="harness-option-new"
                            class="w-full flex items-center gap-2 px-2 py-1.5 rounded-md text-start text-xs text-ink-2 hover:text-ink hover:bg-surface-subtle"
                            @click="edit('', close)"
                        >
                            <Icon name="heroicons-plus" class="w-4 h-4 flex-shrink-0" />
                            {{ $t('harnesses.new') }}
                        </button>
                    </div>
                </template>

                <!-- Connectors: any number, each on or off -->
                <template v-if="connectors.length">
                    <div
                        class="px-3 pt-2 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted"
                        :class="{ 'mt-1 border-t border-line-subtle': options.length || canCreate }"
                    >
                        {{ $t('connectors.title') }}
                    </div>
                    <div data-testid="connectors-panel">
                        <ConnectorsList :connectors="connectors" @browse="close(); showBrowse = true" @credentials="openCredentials" />
                    </div>
                </template>
            </div>
        </template>
    </UPopover>
    <HarnessQuickEdit v-if="editorMounted" v-model="editorOpen" :harness-id="editing" :can-create="canCreate" @saved="onSaved" />
    <BrowseConnectorsModal v-model="showBrowse" @changed="loadConnectors({ force: true })" />
    <UserDataSourceCredentialsModal v-model="showCredsModal" :data-source="credsDs" @saved="onCredsSaved" />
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

interface HarnessOption { id: string; name: string; description?: string | null; scope: string; is_default: boolean; can_manage?: boolean }

const props = defineProps<{
    modelValue: string
    dataSourceIds: string[]
    compact?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: string): void; (e: 'pick', value: string): void }>()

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
// The harness this conversation runs with, or '' for the organization's settings.
const harnessName = computed(() => selected.value?.name || automatic.value?.name || '')
const automaticHint = computed(() =>
    automatic.value ? t('harnesses.picker.automaticUses', { name: automatic.value.name }) : t('harnesses.picker.automaticNone'))
const tooltip = computed(() =>
    harnessName.value ? t('harnesses.picker.tooltip', { name: harnessName.value }) : t('harnesses.picker.menuTitle'))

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
watch(menuOpen, (open) => { if (open) { loadConnectors(); load() } })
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
onMounted(() => { load(); loadConnectors() })
defineExpose({ reload: load })
</script>
