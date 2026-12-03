<template>
    <!-- Where the reader is: the tab's top, the folders above they can see,
         this folder. Each step opens that place; a step that takes
         dashboards (edit there) is also a drop target. -->
    <nav :aria-label="$t('dashboardFolders.breadcrumbs')" data-testid="folder-breadcrumbs">
        <ol class="flex flex-wrap items-center gap-1 text-sm min-w-0">
            <li class="flex items-center min-w-0">
                <button
                    type="button"
                    class="px-1.5 py-0.5 rounded-md text-ink-muted hover:text-ink hover:bg-gray-100 dark:hover:bg-gray-800 truncate"
                    :class="dropOn === '' ? DROP_ON : ''"
                    data-testid="folder-breadcrumb-root"
                    @click="emit('open', '')"
                    @dragover="onDragOver($event, '', rootAccepts, OWN_DASHBOARD_DRAG_TYPE)"
                    @dragleave="dropOn = null"
                    @drop="onDrop($event, '', rootAccepts, OWN_DASHBOARD_DRAG_TYPE)"
                >{{ rootLabel }}</button>
            </li>
            <template v-for="crumb in crumbs" :key="crumb.id">
                <li aria-hidden="true" class="text-ink-muted">
                    <UIcon name="i-heroicons-chevron-right" class="w-3.5 h-3.5 rtl-flip" />
                </li>
                <li class="flex items-center min-w-0">
                    <button
                        type="button"
                        class="px-1.5 py-0.5 rounded-md text-ink-muted hover:text-ink hover:bg-gray-100 dark:hover:bg-gray-800 truncate max-w-[14rem]"
                        :class="dropOn === crumb.id ? DROP_ON : ''"
                        @click="emit('open', crumb.id)"
                        @dragover="onDragOver($event, crumb.id, crumb.can_add)"
                        @dragleave="dropOn = null"
                        @drop="onDrop($event, crumb.id, crumb.can_add)"
                    ><bdi>{{ crumb.name }}</bdi></button>
                </li>
            </template>
            <template v-if="current">
                <li aria-hidden="true" class="text-ink-muted">
                    <UIcon name="i-heroicons-chevron-right" class="w-3.5 h-3.5 rtl-flip" />
                </li>
                <li class="flex items-center gap-1.5 min-w-0 px-1.5 font-medium text-ink" aria-current="page">
                    <UIcon name="i-heroicons-folder-open" class="w-4 h-4 shrink-0 text-amber-500" aria-hidden="true" />
                    <bdi class="truncate max-w-[20rem]" data-testid="folder-breadcrumb-current">{{ current.name }}</bdi>
                    <UTooltip v-if="current.limited_access" :text="$t('dashboardFolders.share.limited')">
                        <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 text-ink-muted" :aria-label="$t('dashboardFolders.share.limited')" />
                    </UTooltip>
                </li>
            </template>
        </ol>
    </nav>
</template>

<script setup lang="ts">
import { DASHBOARD_DRAG_TYPE, OWN_DASHBOARD_DRAG_TYPE } from '~/utils/dashboardFolders'

defineProps<{
    rootLabel: string
    // can_add: the reader may put dashboards there (edit), so it takes drops.
    crumbs: Array<{ id: string; name: string; can_add?: boolean }>
    current: { id: string; name: string; limited_access?: boolean } | null
    // Dropping a dashboard on the tab's top takes it out of its folder (My
    // only, and only one the reader owns: it goes to its owner's top).
    rootAccepts?: boolean
}>()
const emit = defineEmits<{
    (e: 'open', folderId: string): void
    (e: 'drop-dashboard', payload: { dashboardId: string; folderId: string | null }): void
}>()

const DROP_ON = 'ring-2 ring-blue-400 bg-blue-50 dark:bg-blue-950 text-ink'
const dropOn = ref<string | null>(null)

const onDragOver = (event: DragEvent, id: string, accepts: boolean | undefined, type = DASHBOARD_DRAG_TYPE) => {
    if (!accepts || !event.dataTransfer?.types.includes(type)) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    dropOn.value = id
}
const onDrop = (event: DragEvent, id: string, accepts: boolean | undefined, type = DASHBOARD_DRAG_TYPE) => {
    dropOn.value = null
    const dashboardId = event.dataTransfer?.getData(type)
    if (!accepts || !dashboardId) return
    event.preventDefault()
    emit('drop-dashboard', { dashboardId, folderId: id || null })
}
</script>
