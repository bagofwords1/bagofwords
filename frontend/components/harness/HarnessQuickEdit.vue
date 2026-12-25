<template>
    <!-- Edit or create a harness without leaving the conversation: its name
         and the settings it changes. Where it applies and who it is shared
         with stay on the full page (Admin > Harnesses).

         Layout: a fixed header and footer around one scrolling list, so the
         modal never grows past the window and nothing opens inside it. -->
    <UModal v-model="open" :ui="{ width: 'sm:max-w-2xl' }">
        <div class="flex flex-col max-h-[85vh]" data-testid="harness-quick-edit">
            <!-- Header -->
            <div class="shrink-0 px-5 pt-5 pb-4 border-b border-line-subtle">
                <div class="flex items-start justify-between gap-4">
                    <div class="min-w-0">
                        <h3 class="text-base font-semibold text-ink">{{ isNew ? $t('harnesses.newTitle') : $t('harnesses.quick.title') }}</h3>
                        <p class="mt-0.5 text-xs text-ink-muted">{{ $t('harnesses.quick.hint') }}</p>
                    </div>
                    <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('common.close')" @click="open = false" />
                </div>
                <template v-if="!loading">
                    <div class="mt-4 flex flex-col sm:flex-row gap-3">
                        <div class="flex-1 min-w-0">
                            <label for="harness-quick-name" class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.fields.name') }}</label>
                            <UInput
                                id="harness-quick-name"
                                v-model="name"
                                size="sm"
                                maxlength="120"
                                :placeholder="$t('harnesses.fields.namePlaceholder')"
                                data-testid="harness-quick-name"
                            />
                        </div>
                        <div class="sm:w-56">
                            <label for="harness-quick-search" class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.quick.find') }}</label>
                            <UInput
                                id="harness-quick-search"
                                v-model="search"
                                size="sm"
                                icon="i-heroicons-magnifying-glass"
                                :placeholder="$t('harnesses.quick.findPlaceholder')"
                                data-testid="harness-quick-search"
                            />
                        </div>
                    </div>
                    <!-- Who a save reaches: an edit here changes it for all of them at once. -->
                    <p v-if="!isNew" class="mt-2 flex items-center gap-1.5 text-xs text-ink-muted" data-testid="harness-quick-used-by">
                        <UIcon :name="shared ? 'i-heroicons-users' : 'i-heroicons-user'" class="w-3.5 h-3.5 shrink-0" />
                        {{ usedBy }}
                    </p>
                </template>
            </div>

            <!-- Settings and custom decisions share the scrolling body. -->
            <div v-if="!loading" class="shrink-0 flex gap-1 px-5 border-b border-line-subtle" role="tablist">
                <button
                    v-for="name in tabs" :key="name" type="button" role="tab" :aria-selected="tab === name"
                    class="px-3 py-2 text-xs font-medium border-b-2 -mb-px"
                    :class="tab === name ? 'border-primary-500 text-ink' : 'border-transparent text-ink-muted hover:text-ink'"
                    :data-testid="`harness-quick-tab-${name}`"
                    @click="tab = name"
                >{{ $t(`harnesses.quick.tabs.${name}`) }}</button>
            </div>
            <div v-if="tab === 'decisions'" class="flex-1 min-h-0 overflow-y-auto px-5 py-4" data-testid="harness-quick-decisions">
                <HarnessDecisions v-if="harnessId" :harness-id="harnessId" />
                <p v-else class="py-8 text-center text-sm text-ink-muted">{{ $t('harnesses.quick.decisionsAfterCreate') }}</p>
            </div>

            <!-- Settings: the one part that scrolls -->
            <div v-show="tab === 'settings'" class="flex-1 min-h-0 overflow-y-auto" data-testid="harness-quick-settings">
                <SettingsLoading v-if="loading" />
                <p v-else-if="!visibleGroups.length" class="px-5 py-8 text-center text-sm text-ink-muted">{{ $t('harnesses.quick.noMatch') }}</p>
                <div v-for="group in visibleGroups" v-else :key="group.key" :data-testid="`harness-quick-group-${group.key}`" class="border-b border-line-subtle last:border-b-0">
                    <button
                        type="button"
                        class="w-full flex items-center justify-between gap-3 px-5 py-2 text-start hover:bg-surface-subtle"
                        :aria-expanded="isOpen(group.key)"
                        :data-testid="`harness-quick-group-toggle-${group.key}`"
                        @click="toggleGroup(group.key)"
                    >
                        <span class="text-xs font-medium uppercase tracking-wide text-ink-muted">{{ $t(`harnesses.groups.${group.key}`) }}</span>
                        <span class="flex items-center gap-2 text-xs text-ink-muted">
                            <span v-if="changedIn(group.settings)" class="nums text-ink">{{ $t('harnesses.settings.changedInGroup', { n: changedIn(group.settings) }) }}</span>
                            <UIcon name="i-heroicons-chevron-down" class="w-3.5 h-3.5 transition-transform" :class="{ 'rotate-180': isOpen(group.key) }" />
                        </span>
                    </button>
                    <div v-if="isOpen(group.key)">
                        <div
                            v-for="setting in group.settings"
                            :key="setting.key"
                            :data-testid="`harness-quick-setting-${setting.key}`"
                            class="flex items-center gap-3 ps-5 pe-4 min-h-[2.25rem] py-0.5 hover:bg-surface-subtle"
                            :class="{ 'bg-surface-subtle/60': setting.key in config }"
                        >
                            <div class="min-w-0 flex items-center gap-1.5 text-sm text-ink">
                                <span class="truncate" :title="settingDescription(setting)">{{ settingLabel(setting) }}</span>
                                <UTooltip v-if="setting.locked" :text="lockHint(setting)">
                                    <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 text-ink-muted" />
                                </UTooltip>
                            </div>
                            <span class="ms-auto shrink-0 max-w-[14rem] truncate text-xs text-ink-muted">
                                {{ $t('harnesses.settings.organizationValue', { value: formatValue(setting, setting.organization_value) }) }}
                            </span>
                            <div v-if="setting.key in config" class="shrink-0 flex items-center gap-1">
                                <HarnessSettingControl
                                    v-model="config[setting.key]"
                                    :setting="setting"
                                    :label="settingLabel(setting)"
                                    :disabled="setting.locked"
                                    compact
                                />
                                <UTooltip :text="$t('harnesses.settings.reset')">
                                    <UButton
                                        size="xs" color="gray" variant="ghost" icon="i-heroicons-arrow-uturn-left"
                                        :aria-label="$t('harnesses.settings.reset')"
                                        :data-testid="`harness-quick-reset-${setting.key}`"
                                        @click="delete config[setting.key]"
                                    />
                                </UTooltip>
                            </div>
                            <UButton
                                v-else-if="!setting.locked"
                                size="xs" color="gray" variant="ghost" class="shrink-0"
                                :data-testid="`harness-quick-change-${setting.key}`"
                                @click="config[setting.key] = startValue(setting)"
                            >{{ $t('harnesses.settings.change') }}</UButton>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Footer -->
            <div class="shrink-0 flex items-center justify-between gap-3 px-5 py-3 border-t border-line-subtle">
                <div class="min-w-0 flex items-center gap-3 text-xs text-ink-muted">
                    <span class="nums" data-testid="harness-quick-count">{{ $t('harnesses.changedCount', { n: changedCount }, changedCount) }}</span>
                    <NuxtLink
                        v-if="!isNew && canOpenFull"
                        :to="`/settings/harnesses/${harnessId}`"
                        class="hover:text-ink underline-offset-2 hover:underline"
                        data-testid="harness-quick-full"
                    >{{ $t('harnesses.quick.openFull') }}</NuxtLink>
                </div>
                <div class="shrink-0 flex items-center gap-2">
                    <UButton
                        v-if="!isNew && canCreate"
                        color="gray" variant="ghost" size="sm"
                        :loading="saving === 'copy'" :disabled="!!saving || loading || !name.trim()"
                        data-testid="harness-quick-copy"
                        @click="save(true)"
                    >{{ $t('harnesses.quick.saveCopy') }}</UButton>
                    <UButton
                        size="sm"
                        :loading="saving === 'save'" :disabled="!!saving || loading || !name.trim()"
                        data-testid="harness-quick-save"
                        @click="save(false)"
                    >{{ isNew ? $t('harnesses.create') : $t('common.save') }}</UButton>
                </div>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import HarnessSettingControl from '~/components/harness/HarnessSettingControl.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import type { HarnessSetting } from '~/composables/useHarnessSettings'

const props = defineProps<{
    modelValue: boolean
    // The harness to edit; '' creates a new one.
    harnessId: string
    canCreate?: boolean
}>()
const emit = defineEmits<{
    (e: 'update:modelValue', value: boolean): void
    // The harness that was saved or created, to select it and refresh the list.
    (e: 'saved', id: string): void
}>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const { settingLabel, settingDescription, formatValue, startValue, cleanConfig, lockHint, isOffered } = useHarnessSettings()

const open = computed({ get: () => props.modelValue, set: (v) => emit('update:modelValue', v) })
const isNew = computed(() => !props.harnessId)
const tabs = ['settings', 'decisions'] as const
const tab = ref<'settings' | 'decisions'>('settings')
const canOpenFull = computed(() => useCanAccessHarnesses())

const loading = ref(false)
const saving = ref<'' | 'save' | 'copy'>('')
const catalog = ref<HarnessSetting[]>([])
const groupOrder = ref<string[]>([])
const search = ref('')
const name = ref('')
const config = reactive<Record<string, any>>({})
const harness = ref<any>(null)

const changedCount = computed(() => catalog.value.filter(s => s.key in config).length)
const changedIn = (settings: HarnessSetting[]) => settings.filter(s => s.key in config).length

// Every setting is listed, by group. Searching narrows the list by name and
// opens whatever matches.
const needle = computed(() => search.value.trim().toLowerCase())
const visibleGroups = computed(() =>
    groupOrder.value
        .map(key => ({
            key,
            settings: catalog.value.filter(s => s.group === key && isOffered(s, config)
                && (!needle.value || settingLabel(s).toLowerCase().includes(needle.value) || s.key.includes(needle.value))),
        }))
        .filter(g => g.settings.length))
const openGroups = ref<string[]>([])
const isOpen = (key: string) => !!needle.value || openGroups.value.includes(key)
function toggleGroup(key: string) {
    openGroups.value = openGroups.value.includes(key) ? openGroups.value.filter(k => k !== key) : [...openGroups.value, key]
}

const shared = computed(() => !!harness.value && (harness.value.scope === 'agents' || harness.value.is_public))
const usedBy = computed(() => {
    const h = harness.value
    if (!h) return ''
    if (h.scope === 'agents') return t('harnesses.quick.usedByAgents', { names: (h.agents || []).map((a: any) => a.name).join(', ') })
    return h.is_public ? t('harnesses.quick.usedByEveryone') : t('harnesses.quick.usedByShared')
})

async function load() {
    loading.value = true
    try {
        for (const key of Object.keys(config)) delete config[key]
        name.value = ''
        harness.value = null
        const { data } = await useMyFetch('/harnesses/default', { method: 'GET' })
        catalog.value = ((data.value as any)?.settings || []) as HarnessSetting[]
        groupOrder.value = ((data.value as any)?.groups || []) as string[]
        search.value = ''
        if (!isNew.value) {
            const { data: h, error } = await useMyFetch(`/harnesses/${props.harnessId}`, { method: 'GET' })
            if (error.value || !h.value) throw error.value
            harness.value = h.value
            name.value = (h.value as any).name || ''
            Object.assign(config, (h.value as any).config || {})
        }
        // Start with what this harness changes in view; a new one starts on
        // its first group, so the list is never a wall of closed headers.
        const withChanges = groupOrder.value.filter(key => catalog.value.some(s => s.group === key && s.key in config))
        openGroups.value = withChanges.length ? withChanges : groupOrder.value.slice(0, 1)
    } catch (e) {
        toast.add({ title: t('harnesses.loadFailed'), description: getErrorMessage(e), color: 'red' })
        open.value = false
    } finally {
        loading.value = false
    }
}

async function save(asCopy: boolean) {
    saving.value = asCopy ? 'copy' : 'save'
    try {
        const create = asCopy || isNew.value
        // A copy is the caller's own: private, for all conversations, until
        // they say otherwise on the full page.
        const body = create
            ? { name: asCopy ? t('harnesses.quick.copyName', { name: name.value.trim() }) : name.value.trim(), config: cleanConfig(config) }
            : { name: name.value.trim(), config: cleanConfig(config) }
        const { data, error } = await useMyFetch(create ? '/harnesses' : `/harnesses/${props.harnessId}`, {
            method: create ? 'POST' : 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        })
        if (error.value) throw error.value
        toast.add({ title: t('harnesses.saved'), color: 'green' })
        emit('saved', String((data.value as any)?.id || props.harnessId))
        open.value = false
    } catch (e) {
        toast.add({ title: t('harnesses.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        saving.value = ''
    }
}

watch(() => [props.modelValue, props.harnessId], ([isOpen]) => { if (isOpen) { tab.value = 'settings'; load() } }, { immediate: true })
</script>
