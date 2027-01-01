<template>
    <!-- Your own yes/no questions for the judge. The organization's are asked
         about every answer; a harness adds its own on top. -->
    <div data-testid="judge-questions">
        <div class="flex items-start justify-between gap-4">
            <div class="min-w-0">
                <component :is="section ? 'h2' : 'div'" class="text-ink" :class="section ? 'text-base font-semibold' : 'text-sm font-medium'">{{ $t(section ? 'settings.judge.questions.titleHarness' : 'settings.judge.questions.title') }}</component>
                <p class="mt-1 text-sm text-ink-muted leading-relaxed">
                    {{ $t(isOrg ? 'settings.judge.questions.descriptionOrg' : 'settings.judge.questions.descriptionHarness') }}
                </p>
            </div>
            <UTooltip v-if="canEdit" :text="$t('settings.judge.questions.limitReached', { n: limit })" :prevent="own.length < limit">
                <UButton size="sm" :color="section ? 'primary' : 'gray'" icon="i-heroicons-plus" class="shrink-0" :disabled="own.length >= limit" data-testid="judge-question-add" @click="openForm()">
                    {{ $t('settings.judge.questions.add') }}
                </UButton>
            </UTooltip>
        </div>

        <SettingsLoading v-if="loading" />
        <div v-else class="mt-3 bow-table-card divide-y divide-line-subtle">
            <p v-if="!rows.length" class="px-4 py-5 text-sm text-ink-muted text-center" data-testid="judge-questions-empty">
                {{ $t('settings.judge.questions.empty') }}
            </p>
            <div v-for="q in rows" :key="q.id" class="flex items-center gap-4 px-4 py-3" :data-testid="`judge-question-${q.id}`">
                <div class="flex-1 min-w-0">
                    <div v-text-dir class="text-sm text-ink break-words">{{ q.question }}</div>
                    <div v-if="q.yes_when" v-text-dir class="mt-0.5 text-xs text-ink-muted truncate" :title="q.yes_when">{{ q.yes_when }}</div>
                </div>
                <span v-if="q.source === 'organization' && !isOrg" class="text-xs text-ink-muted shrink-0">{{ $t('settings.judge.questions.fromOrganization') }}</span>
                <UButton v-else-if="canEdit" size="xs" color="gray" variant="ghost" class="shrink-0" :data-testid="`judge-question-edit-${q.id}`" @click="openForm(q)">
                    {{ $t('common.edit') }}
                </UButton>
            </div>
        </div>

        <UModal v-model="showForm" :ui="{ width: 'sm:max-w-lg' }">
            <form class="p-5 space-y-4" data-testid="judge-question-form" @submit.prevent="save">
                <div class="flex items-start justify-between gap-4">
                    <h3 class="text-base font-semibold text-ink">{{ $t(editing ? 'settings.judge.questions.editTitle' : 'settings.judge.questions.add') }}</h3>
                    <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('common.close')" @click="showForm = false" />
                </div>
                <div>
                    <label for="judge-question" class="block text-xs font-medium text-ink mb-1">{{ $t('settings.judge.questions.question') }}</label>
                    <UInput id="judge-question" v-model="form.question" v-text-dir maxlength="300" :placeholder="$t('settings.judge.questions.placeholder')" data-testid="judge-question-text" />
                    <p class="mt-1 text-xs text-ink-muted">{{ $t('settings.judge.questions.hint') }}</p>
                </div>
                <div>
                    <label for="judge-yes-when" class="block text-xs font-medium text-ink mb-1">
                        {{ $t('settings.judge.questions.yesWhen') }} <span class="font-normal text-ink-muted">{{ $t('settings.judge.questions.optional') }}</span>
                    </label>
                    <UTextarea id="judge-yes-when" v-model="form.yes_when" v-text-dir :rows="2" maxlength="1000" :placeholder="$t('settings.judge.questions.yesWhenPlaceholder')" data-testid="judge-question-yes-when" />
                </div>
                <p v-if="editing && changed" class="text-xs text-ink-muted" data-testid="judge-question-changed">{{ $t('settings.judge.questions.changedHint') }}</p>
                <div class="flex items-center justify-between gap-3 pt-1">
                    <UButton v-if="editing" color="red" variant="ghost" size="sm" :loading="saving === 'delete'" :disabled="!!saving" data-testid="judge-question-delete" @click="remove">
                        {{ $t('common.delete') }}
                    </UButton>
                    <span v-else />
                    <div class="flex items-center gap-2">
                        <UButton color="gray" variant="ghost" size="sm" :disabled="!!saving" @click="showForm = false">{{ $t('common.cancel') }}</UButton>
                        <UButton type="submit" size="sm" :loading="saving === 'save'" :disabled="!!saving || form.question.trim().length < 3" data-testid="judge-question-save">
                            {{ $t(editing ? 'common.save' : 'settings.judge.questions.add') }}
                        </UButton>
                    </div>
                </div>
            </form>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import SettingsLoading from '~/components/settings/SettingsLoading.vue'

interface Question { id: string; source: 'organization' | 'harness'; question: string; yes_when: string | null }

// A harness id, or "default" for the organization's own. `section`: it stands
// on its own on the page instead of inside the judge's settings.
const props = defineProps<{ harnessId: string; section?: boolean }>()
const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const isOrg = computed(() => props.harnessId === 'default')
const own = ref<Question[]>([])
const inherited = ref<Question[]>([])
const canEdit = ref(false)
const limit = ref(10)
const loading = ref(true)
const rows = computed(() => [...own.value, ...inherited.value])

const form = reactive({ question: '', yes_when: '' })
const editing = ref<Question | null>(null)
const showForm = ref(false)
const saving = ref<'' | 'save' | 'delete'>('')
const changed = computed(() => !!editing.value && form.question.trim() !== editing.value.question)

const failed = (e: unknown, key: string) =>
    toast.add({ title: t(key), description: getErrorMessage(e), color: 'red' })

async function load() {
    try {
        const { data, error } = await useMyFetch<any>(`/harnesses/${props.harnessId}/judge-questions`, { method: 'GET' })
        if (error.value) throw error.value
        own.value = data.value?.own || []
        inherited.value = data.value?.inherited || []
        canEdit.value = !!data.value?.can_edit
        limit.value = data.value?.limit || 10
    } catch (e) {
        failed(e, 'settings.judge.questions.loadFailed')
    } finally {
        loading.value = false
    }
}

function openForm(q?: Question) {
    editing.value = q || null
    Object.assign(form, { question: q?.question || '', yes_when: q?.yes_when || '' })
    showForm.value = true
}

async function send(kind: 'save' | 'delete', url: string, options: any) {
    saving.value = kind
    try {
        const { error } = await useMyFetch(url, options)
        if (error.value) throw error.value
        showForm.value = false
        await load()
    } catch (e) {
        failed(e, 'settings.judge.questions.saveFailed')
    } finally {
        saving.value = ''
    }
}

const save = () => send('save',
    editing.value ? `/judge/questions/${editing.value.id}` : `/harnesses/${props.harnessId}/judge-questions`,
    { method: editing.value ? 'PUT' : 'POST', body: { question: form.question.trim(), yes_when: form.yes_when.trim() } })
const remove = () => editing.value && send('delete', `/judge/questions/${editing.value.id}`, { method: 'DELETE' })

watch(() => props.harnessId, () => { loading.value = true; load() }, { immediate: true })
</script>
