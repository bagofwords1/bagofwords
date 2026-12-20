<template>
    <!-- Edit a harness without leaving the conversation: its name and the
         settings it changes. Where it applies and who it is shared with stay
         on the full page (Admin > Harnesses). -->
    <UModal v-model="open" :ui="{ width: 'sm:max-w-lg' }">
        <div class="p-5" data-testid="harness-quick-edit">
            <div class="flex items-start justify-between gap-4">
                <h3 class="text-base font-semibold text-ink">{{ isNew ? $t('harnesses.newTitle') : $t('harnesses.quick.title') }}</h3>
                <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('common.close')" @click="open = false" />
            </div>

            <SettingsLoading v-if="loading" />

            <template v-else>
                <UInput
                    v-model="name"
                    class="mt-4"
                    maxlength="120"
                    :placeholder="$t('harnesses.fields.namePlaceholder')"
                    :aria-label="$t('harnesses.fields.name')"
                    data-testid="harness-quick-name"
                />
                <!-- Who a save reaches: an edit here changes it for all of them at once. -->
                <p v-if="!isNew" class="mt-2 flex items-center gap-1.5 text-xs text-ink-muted" data-testid="harness-quick-used-by">
                    <UIcon :name="shared ? 'i-heroicons-users' : 'i-heroicons-user'" class="w-3.5 h-3.5 shrink-0" />
                    {{ usedBy }}
                </p>

                <div class="mt-4 bow-table-card divide-y divide-line-subtle">
                    <div v-if="!changed.length" class="px-4 py-3 text-xs text-ink-muted">{{ $t('harnesses.quick.nothingChanged') }}</div>
                    <div
                        v-for="setting in changed"
                        :key="setting.key"
                        :data-testid="`harness-quick-setting-${setting.key}`"
                        class="flex items-center justify-between gap-3 px-4 py-2"
                    >
                        <div class="min-w-0">
                            <div class="flex items-center gap-1.5 text-sm text-ink">
                                <span class="truncate">{{ settingLabel(setting) }}</span>
                                <UTooltip v-if="setting.locked" :text="lockHint(setting)">
                                    <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 text-ink-muted" />
                                </UTooltip>
                            </div>
                            <div class="text-2xs text-ink-muted truncate">
                                {{ $t('harnesses.settings.organizationValue', { value: formatValue(setting, setting.organization_value) }) }}
                            </div>
                        </div>
                        <div class="shrink-0 flex items-center gap-1">
                            <HarnessSettingControl
                                v-model="config[setting.key]"
                                :setting="setting"
                                :label="settingLabel(setting)"
                                :disabled="setting.locked"
                                compact
                            />
                            <UButton
                                size="xs" color="gray" variant="ghost" icon="i-heroicons-x-mark"
                                :aria-label="$t('harnesses.settings.reset')"
                                :data-testid="`harness-quick-reset-${setting.key}`"
                                @click="delete config[setting.key]"
                            />
                        </div>
                    </div>
                    <div class="px-4 py-2">
                        <USelectMenu
                            :model-value="null"
                            :options="addable"
                            option-attribute="label"
                            searchable
                            size="sm"
                            :placeholder="$t('harnesses.quick.addSetting')"
                            data-testid="harness-quick-add"
                            @update:model-value="add"
                        >
                            <template #label>
                                <span class="text-ink-muted">{{ $t('harnesses.quick.addSetting') }}</span>
                            </template>
                            <template #option="{ option }">
                                <span class="truncate">{{ option.label }}</span>
                                <span class="text-2xs text-ink-muted">{{ option.group }}</span>
                            </template>
                        </USelectMenu>
                    </div>
                </div>

                <div class="mt-5 flex items-center justify-between gap-3">
                    <NuxtLink
                        v-if="!isNew && canOpenFull"
                        :to="`/settings/harnesses/${harnessId}`"
                        class="text-xs text-ink-muted hover:text-ink"
                        data-testid="harness-quick-full"
                    >{{ $t('harnesses.quick.openFull') }}</NuxtLink>
                    <span v-else />
                    <div class="flex items-center gap-2">
                        <UButton
                            v-if="!isNew && canCreate"
                            color="gray" variant="ghost" size="sm"
                            :loading="saving === 'copy'" :disabled="!!saving || !name.trim()"
                            data-testid="harness-quick-copy"
                            @click="save(true)"
                        >{{ $t('harnesses.quick.saveCopy') }}</UButton>
                        <UButton
                            size="sm"
                            :loading="saving === 'save'" :disabled="!!saving || !name.trim()"
                            data-testid="harness-quick-save"
                            @click="save(false)"
                        >{{ isNew ? $t('harnesses.create') : $t('common.save') }}</UButton>
                    </div>
                </div>
            </template>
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
const { settingLabel, formatValue, startValue, cleanConfig, lockHint } = useHarnessSettings()

const open = computed({ get: () => props.modelValue, set: (v) => emit('update:modelValue', v) })
const isNew = computed(() => !props.harnessId)
const canOpenFull = computed(() => useCanAccessHarnesses())

const loading = ref(false)
const saving = ref<'' | 'save' | 'copy'>('')
const catalog = ref<HarnessSetting[]>([])
const name = ref('')
const config = reactive<Record<string, any>>({})
const harness = ref<any>(null)

const changed = computed(() => catalog.value.filter(s => s.key in config))
const addable = computed(() =>
    catalog.value
        .filter(s => !(s.key in config) && !s.locked)
        .map(s => ({ key: s.key, label: settingLabel(s), group: t(`harnesses.groups.${s.group}`) })))

const shared = computed(() => !!harness.value && (harness.value.scope === 'agents' || harness.value.is_public))
const usedBy = computed(() => {
    const h = harness.value
    if (!h) return ''
    if (h.scope === 'agents') return t('harnesses.quick.usedByAgents', { names: (h.agents || []).map((a: any) => a.name).join(', ') })
    return h.is_public ? t('harnesses.quick.usedByEveryone') : t('harnesses.quick.usedByShared')
})

function add(option: { key: string } | null) {
    const setting = option && catalog.value.find(s => s.key === option.key)
    if (setting) config[setting.key] = startValue(setting)
}

async function load() {
    loading.value = true
    try {
        for (const key of Object.keys(config)) delete config[key]
        name.value = ''
        harness.value = null
        const { data } = await useMyFetch('/harnesses/default', { method: 'GET' })
        catalog.value = ((data.value as any)?.settings || []) as HarnessSetting[]
        if (!isNew.value) {
            const { data: h, error } = await useMyFetch(`/harnesses/${props.harnessId}`, { method: 'GET' })
            if (error.value || !h.value) throw error.value
            harness.value = h.value
            name.value = (h.value as any).name || ''
            Object.assign(config, (h.value as any).config || {})
        }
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

watch(() => [props.modelValue, props.harnessId], ([isOpen]) => { if (isOpen) load() }, { immediate: true })
</script>
