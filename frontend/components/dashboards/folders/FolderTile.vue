<template>
    <!-- One folder at the top of a place: opens it; its menu has only what
         the reader may do. A folder they may add to takes dropped dashboards. -->
    <div
        class="group/folder relative flex items-center gap-3 rounded-xl border bg-white dark:bg-gray-900 px-3 py-2.5 transition"
        :class="dropping ? 'border-blue-400 ring-2 ring-blue-300 bg-blue-50 dark:bg-blue-950' : 'border-gray-200 dark:border-gray-700 hover:border-blue-300 hover:shadow-sm'"
        data-testid="folder-tile"
        @dragover="onDragOver"
        @dragleave="dropping = false"
        @drop="onDrop"
    >
        <button
            type="button"
            class="flex items-center gap-3 min-w-0 flex-1 text-start outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded-md"
            :aria-label="$t('dashboardFolders.openFolder', { name: folder.name })"
            data-testid="folder-tile-open"
            @click="emit('action', 'open')"
        >
            <span class="relative shrink-0">
                <UIcon name="i-heroicons-folder-solid" class="w-8 h-8 text-amber-400" aria-hidden="true" />
                <UIcon
                    v-if="folder.shared"
                    name="i-heroicons-user-group-solid"
                    class="absolute -bottom-0.5 -end-1 w-3.5 h-3.5 text-amber-700 bg-white dark:bg-gray-900 rounded-full"
                    aria-hidden="true"
                />
            </span>
            <span class="min-w-0">
                <span class="flex items-center gap-1 text-sm font-medium text-ink">
                    <bdi class="truncate" data-testid="folder-tile-name">{{ folder.name }}</bdi>
                    <UIcon v-if="folder.limited_access" name="i-heroicons-lock-closed" class="w-3 h-3 shrink-0 text-ink-muted" aria-hidden="true" />
                </span>
                <span class="block text-xs text-ink-muted truncate">
                    {{ countLine }}<template v-if="folder.shared"> · {{ $t('dashboardFolders.sharedLabel') }}</template>
                    <template v-if="showOwner && folder.owner?.name"> · {{ $t('dashboards.card.by', { name: folder.owner.name }) }}</template>
                </span>
            </span>
        </button>

        <UDropdown
            :items="menu"
            :popper="{ placement: 'bottom-end' }"
            :ui="{ width: 'w-48', padding: 'p-1', item: { size: 'text-xs', padding: 'px-2 py-1.5', icon: { base: 'flex-shrink-0 w-3.5 h-3.5' } } }"
        >
            <UButton
                color="gray"
                variant="ghost"
                size="xs"
                square
                icon="i-heroicons-ellipsis-vertical"
                class="text-ink-muted [@media(hover:hover)]:opacity-0 group-hover/folder:opacity-100 focus:opacity-100"
                :aria-label="$t('dashboardFolders.menuFor', { name: folder.name })"
                data-testid="folder-tile-menu"
            />
        </UDropdown>
    </div>
</template>

<script setup lang="ts">
import type { DashboardFolder } from '~/composables/useDashboardFolders'
import { DASHBOARD_DRAG_TYPE, folderActions, type FolderAction } from '~/utils/dashboardFolders'

const props = defineProps<{ folder: DashboardFolder; showOwner?: boolean }>()
const emit = defineEmits<{
    (e: 'action', action: FolderAction): void
    (e: 'drop-dashboard', dashboardId: string): void
}>()
const { t } = useI18n()

const ICONS: Record<FolderAction, string> = {
    open: 'i-heroicons-folder-open',
    openPage: 'i-heroicons-arrow-top-right-on-square',
    rename: 'i-heroicons-pencil',
    share: 'i-heroicons-user-plus',
    move: 'i-heroicons-arrows-right-left',
    delete: 'i-heroicons-trash',
}
const menu = computed(() => {
    const actions = folderActions(props.folder.capabilities)
    const main = actions.filter(a => a !== 'delete').map(a => ({
        label: t(`dashboardFolders.actions.${a}`), icon: ICONS[a], click: () => emit('action', a),
    }))
    return actions.includes('delete')
        ? [main, [{ label: t('dashboardFolders.actions.delete'), icon: ICONS.delete, click: () => emit('action', 'delete') }]]
        : [main]
})

const countLine = computed(() => {
    const { folders, dashboards } = props.folder.counts
    const parts: string[] = []
    if (folders) parts.push(t('dashboardFolders.count.folders', { n: folders }, folders))
    parts.push(t('dashboardFolders.count.dashboards', { n: dashboards }, dashboards))
    return parts.join(' · ')
})

const canDrop = computed(() => props.folder.capabilities.includes('add'))
const dropping = ref(false)
const onDragOver = (event: DragEvent) => {
    if (!canDrop.value || !event.dataTransfer?.types.includes(DASHBOARD_DRAG_TYPE)) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    dropping.value = true
}
const onDrop = (event: DragEvent) => {
    dropping.value = false
    const id = event.dataTransfer?.getData(DASHBOARD_DRAG_TYPE)
    if (!canDrop.value || !id) return
    event.preventDefault()
    emit('drop-dashboard', id)
}
</script>
