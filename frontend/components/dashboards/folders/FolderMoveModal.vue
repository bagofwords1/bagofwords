<template>
    <!-- Where to move a dashboard or a folder: the folders the reader may add
         to, by path. Picking one hands it back (`pick`); the page asks about
         the new audience, if any, and moves. -->
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-lg' }">
        <div class="p-5" data-testid="folder-move-modal">
            <div class="flex items-start justify-between gap-3 mb-3">
                <h2 class="text-base font-medium text-ink min-w-0">
                    {{ $t('dashboardFolders.move.title') }} <bdi class="truncate">{{ item?.name }}</bdi>
                </h2>
                <UButton color="gray" variant="ghost" size="xs" square icon="i-heroicons-x-mark"
                    :aria-label="$t('common.close')" @click="isOpen = false" />
            </div>
            <UInput v-model="search" icon="i-heroicons-magnifying-glass" size="sm" class="mb-3"
                :placeholder="$t('dashboardFolders.move.search')" :aria-label="$t('dashboardFolders.move.search')" />

            <div class="max-h-80 overflow-y-auto rounded-lg border border-gray-200 dark:border-gray-700 divide-y divide-gray-100 dark:divide-gray-800"
                role="listbox" :aria-label="$t('dashboardFolders.move.title')">
                <button
                    v-if="rootOption"
                    type="button"
                    role="option"
                    :aria-selected="selected === ROOT"
                    class="w-full flex items-center gap-2 px-3 py-2 text-start text-sm hover:bg-gray-50 dark:hover:bg-gray-800"
                    :class="selected === ROOT ? 'bg-blue-50 dark:bg-blue-950' : ''"
                    data-testid="folder-move-root"
                    @click="selected = ROOT"
                >
                    <UIcon name="i-heroicons-home" class="w-4 h-4 text-ink-muted shrink-0" aria-hidden="true" />
                    <span class="text-ink">{{ rootOption }}</span>
                </button>
                <div v-if="loading" class="px-3 py-6 text-center text-xs text-ink-muted">{{ $t('dashboardFolders.loading') }}</div>
                <template v-else>
                    <button
                        v-for="entry in targets"
                        :key="entry.id"
                        type="button"
                        role="option"
                        :aria-selected="selected === entry.id"
                        class="w-full flex items-center gap-2 px-3 py-2 text-start hover:bg-gray-50 dark:hover:bg-gray-800"
                        :class="selected === entry.id ? 'bg-blue-50 dark:bg-blue-950' : ''"
                        data-testid="folder-move-target"
                        @click="selected = entry.id"
                    >
                        <UIcon name="i-heroicons-folder" class="w-4 h-4 text-amber-500 shrink-0" aria-hidden="true" />
                        <span class="min-w-0">
                            <bdi class="block text-sm text-ink truncate">{{ entry.name }}</bdi>
                            <bdi v-if="entry.path.length" class="block text-xs text-ink-muted truncate">{{ pathLabel(entry) }}</bdi>
                        </span>
                        <span v-if="!entry.is_owner" class="ms-auto text-2xs text-ink-muted shrink-0">
                            {{ $t(`dashboardFolders.roles.${entry.role}`) }}
                        </span>
                    </button>
                    <p v-if="!targets.length" class="px-3 py-6 text-center text-xs text-ink-muted">
                        {{ search ? $t('dashboardFolders.move.noMatch') : $t('dashboardFolders.move.noTargets') }}
                    </p>
                </template>
            </div>

            <div class="mt-4 flex justify-end gap-2">
                <UButton color="gray" variant="ghost" @click="isOpen = false">{{ $t('dashboardFolders.form.cancel') }}</UButton>
                <UButton color="primary" :disabled="!selected" :loading="busy" data-testid="folder-move-submit" @click="pick">
                    {{ $t('dashboardFolders.move.moveHere') }}
                </UButton>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { useDashboardFolders, type FolderTreeEntry } from '~/composables/useDashboardFolders'
import { moveTargets, pathLabel, type MoveItem } from '~/utils/dashboardFolders'


const props = defineProps<{ item: MoveItem | null; busy?: boolean }>()
const isOpen = defineModel<boolean>({ default: false })
const emit = defineEmits<{ (e: 'pick', target: { folderId: string | null; name: string | null }): void }>()

const { t } = useI18n()
const api = useDashboardFolders()
const ROOT = '__root__'
const entries = ref<FolderTreeEntry[]>([])
const loading = ref(false)
const search = ref('')
const selected = ref<string | null>(null)

watch(isOpen, async (open) => {
    if (!open) return
    search.value = ''
    selected.value = null
    loading.value = true
    try {
        entries.value = (await api.tree()).folders
    } catch {
        entries.value = []
    } finally {
        loading.value = false
    }
})

const targets = computed(() => props.item ? moveTargets(entries.value, props.item, search.value) : [])
const rootOption = computed(() => {
    if (!props.item?.canGoToRoot || !props.item.currentFolderId) return null
    return props.item.kind === 'dashboard' ? t('dashboardFolders.move.noFolder') : t('dashboardFolders.move.topLevel')
})

const pick = () => {
    if (!selected.value) return
    if (selected.value === ROOT) return emit('pick', { folderId: null, name: null })
    const entry = entries.value.find(e => e.id === selected.value)
    emit('pick', { folderId: selected.value, name: entry?.name ?? null })
}
</script>
