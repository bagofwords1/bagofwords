<template>
    <!-- A folder role -- Can view / Can edit / Can manage, each with what it
         allows -- and, on a row of the access list, "Remove access" in the
         same menu: the dashboard share dialog's RoleSelect, with three roles. -->
    <USelectMenu
        :model-value="modelValue"
        :options="options"
        value-attribute="value"
        option-attribute="label"
        :variant="boxed ? 'outline' : 'none'"
        size="sm"
        :disabled="disabled"
        :aria-label="$t('dashboardCollab.share.role')"
        :popper="{ placement: 'bottom-end' }"
        :ui="{ rounded: 'rounded-md', padding: { sm: 'ps-2.5 pe-8 py-1.5' } }"
        :ui-menu="{ width: 'w-64' }"
        :class="boxed ? 'shrink-0' : 'shrink-0 rounded-md hover:bg-gray-100 dark:hover:bg-gray-800'"
        data-testid="folder-role-select"
        @update:model-value="onPick"
    >
        <template #label>
            <span class="text-sm text-gray-700 dark:text-gray-300 whitespace-nowrap">{{ current?.label }}</span>
        </template>
        <template #option="{ option }">
            <div class="flex flex-col py-0.5 w-full" :data-testid="option.value === REMOVE ? 'folder-share-remove' : undefined">
                <span class="text-sm" :class="option.value === REMOVE ? 'text-red-600 dark:text-red-400' : ''">{{ option.label }}</span>
                <span v-if="option.hint" class="text-xs text-ink-muted whitespace-normal">{{ option.hint }}</span>
            </div>
        </template>
    </USelectMenu>
</template>

<script setup lang="ts">
import type { FolderRole } from '~/composables/useDashboardFolders'
import { FOLDER_ROLES } from '~/utils/dashboardFolders'

const REMOVE = '__remove__'
const props = defineProps<{ modelValue: FolderRole; removable?: boolean; boxed?: boolean; disabled?: boolean }>()
const emit = defineEmits<{ (e: 'update:modelValue', value: FolderRole): void; (e: 'remove'): void }>()
const { t } = useI18n()

const options = computed(() => [
    ...FOLDER_ROLES.map(r => ({ value: r, label: t(`dashboardFolders.roles.${r}`), hint: t(`dashboardFolders.roleHint.${r}`) })),
    ...(props.removable ? [{ value: REMOVE, label: t('dashboardCollab.share.removeAccess'), hint: '' }] : []),
])
const current = computed(() => options.value.find(o => o.value === props.modelValue))

function onPick(v: string) {
    if (v === REMOVE) emit('remove')
    else if (v !== props.modelValue) emit('update:modelValue', v as FolderRole)
}
</script>
