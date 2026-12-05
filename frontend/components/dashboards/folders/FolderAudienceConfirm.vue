<template>
    <!-- Before something goes where more people will see it: how many get
         access, and -- for a dashboard that runs with its creator's
         credentials -- that they will see the creator's data. -->
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-md' }">
        <div class="p-5 space-y-3" data-testid="folder-audience-confirm">
            <h2 class="text-base font-medium text-ink">{{ $t('dashboardFolders.audience.title') }}</h2>
            <p class="text-sm text-ink-2">
                <i18n-t :keypath="kind === 'folder' ? 'dashboardFolders.audience.bodyFolder' : 'dashboardFolders.audience.body'"
                    :plural="count" tag="span">
                    <template #n><strong class="nums">{{ count }}</strong></template>
                    <template #folder><bdi class="font-medium">{{ folderName }}</bdi></template>
                </i18n-t>
            </p>
            <p v-if="groups.length" class="text-xs text-ink-muted">
                {{ $t('dashboardFolders.audience.groups', { groups: groups.join(', ') }) }}
            </p>
            <div v-if="creatorData" class="flex gap-2 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-900 px-3 py-2 text-xs text-amber-800 dark:text-amber-200" role="note">
                <UIcon name="i-heroicons-exclamation-triangle" class="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
                <span>{{ $t('dashboardFolders.audience.creatorData') }}</span>
            </div>
            <div class="flex justify-end gap-2 pt-1">
                <UButton color="gray" variant="ghost" @click="isOpen = false">{{ $t('dashboardFolders.form.cancel') }}</UButton>
                <UButton color="primary" :loading="busy" data-testid="folder-audience-confirm-submit" @click="emit('confirm')">
                    {{ $t('dashboardFolders.audience.confirm') }}
                </UButton>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
withDefaults(defineProps<{
    kind: 'dashboard' | 'folder'
    count: number
    folderName: string
    groups?: string[]
    creatorData?: boolean
    busy?: boolean
}>(), { groups: () => [], creatorData: false, busy: false })
const isOpen = defineModel<boolean>({ default: false })
const emit = defineEmits<{ (e: 'confirm'): void }>()
</script>
