<template>
    <!-- A new folder (inside `parentId`, or at the top of My dashboards), or
         an existing one's name and description. -->
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-md' }">
        <form class="p-5 space-y-4" data-testid="folder-form" @submit.prevent="submit">
            <h2 class="text-base font-medium text-ink">
                {{ folder ? $t('dashboardFolders.form.editTitle') : $t('dashboardFolders.form.createTitle') }}
            </h2>
            <p v-if="!folder && parentName" class="-mt-2 text-xs text-ink-muted">
                {{ $t('dashboardFolders.form.inside', { name: parentName }) }}
            </p>
            <UFormGroup :label="$t('dashboardFolders.form.name')" required>
                <UInput
                    ref="nameInput"
                    v-model="name"
                    maxlength="160"
                    :placeholder="$t('dashboardFolders.form.namePlaceholder')"
                    data-testid="folder-form-name"
                    autofocus
                />
            </UFormGroup>
            <UFormGroup :label="$t('dashboardFolders.form.description')" :hint="$t('dashboardFolders.form.optional')"
                :help="$t('dashboardFolders.form.descriptionHelp')">
                <UTextarea v-model="description" :rows="3" maxlength="2000" data-testid="folder-form-description" />
            </UFormGroup>
            <p v-if="error" class="text-xs text-red-600" role="alert">{{ error }}</p>
            <div class="flex justify-end gap-2">
                <UButton color="gray" variant="ghost" @click="isOpen = false">{{ $t('dashboardFolders.form.cancel') }}</UButton>
                <UButton type="submit" color="primary" :loading="saving" :disabled="!name.trim()" data-testid="folder-form-submit">
                    {{ folder ? $t('dashboardFolders.form.save') : $t('dashboardFolders.form.create') }}
                </UButton>
            </div>
        </form>
    </UModal>
</template>

<script setup lang="ts">
import { useDashboardFolders, type DashboardFolder } from '~/composables/useDashboardFolders'

const props = defineProps<{ folder?: DashboardFolder | null; parentId?: string | null; parentName?: string | null }>()
const isOpen = defineModel<boolean>({ default: false })
const emit = defineEmits<{ (e: 'saved', folder: DashboardFolder): void }>()

const api = useDashboardFolders()
const { getErrorMessage } = useErrorMessage()
const name = ref('')
const description = ref('')
const saving = ref(false)
const error = ref('')

watch(isOpen, (open) => {
    if (!open) return
    name.value = props.folder?.name ?? ''
    description.value = props.folder?.description ?? ''
    error.value = ''
})

const submit = async () => {
    if (!name.value.trim() || saving.value) return
    saving.value = true
    error.value = ''
    try {
        const body = { name: name.value.trim(), description: description.value.trim() || null }
        const saved = props.folder
            ? await api.update(props.folder.id, body)
            : await api.create({ ...body, parent_id: props.parentId || null })
        emit('saved', saved)
        isOpen.value = false
    } catch (e) {
        error.value = getErrorMessage(e)
    } finally {
        saving.value = false
    }
}
</script>
