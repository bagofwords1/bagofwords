<template>
    <!-- The two steps have different widths, set on the box inside: a class that
         changes on the panel itself brings back its hidden opening state. -->
    <UModal v-model="open" :ui="{ width: 'sm:w-auto sm:max-w-none', rounded: 'rounded-xl' }">
        <div
            class="flex max-h-[calc(100dvh-4rem)] flex-col sm:w-[calc(100vw-3rem)]"
            :class="view === 'pick' ? 'sm:max-w-2xl' : 'sm:max-w-4xl'"
            data-testid="provider-modal"
        >
            <header class="flex items-center gap-2 border-b border-line px-5 py-3.5">
                <template v-if="view === 'form'">
                    <button type="button" class="flex items-center gap-1 text-sm text-ink-muted hover:text-ink-2" data-testid="provider-back" @click="back">
                        <Icon name="heroicons:chevron-left" class="w-4 h-4 rtl:rotate-180" />
                        {{ $t('settings.llms.form.providers') }}
                    </button>
                    <span class="text-ink-subtle" aria-hidden="true">/</span>
                    <LLMProviderIcon :provider="form.type" :icon="true" class="h-5 w-5" />
                    <h1 class="text-base font-semibold text-ink truncate">
                        {{ form.saved ? form.saved.name : $t('settings.llms.form.newOf', { provider: form.typeName }) }}
                    </h1>
                </template>
                <div v-else>
                    <h1 class="text-base font-semibold text-ink">{{ orgAdmin ? $t('settings.llms.addProvider') : $t('settings.llms.form.providers') }}</h1>
                    <p v-if="orgAdmin" class="text-sm text-ink-muted">{{ $t('settings.llms.form.pickSubtitle') }}</p>
                </div>
                <button type="button" class="ms-auto self-start text-ink-muted hover:text-ink-2" :aria-label="$t('settings.llms.cancel')" @click="open = false">
                    <Icon name="heroicons:x-mark" class="w-5 h-5 block" />
                </button>
            </header>

            <div v-if="!ready" class="flex justify-center p-10"><Spinner class="w-5 h-5" /></div>

            <div v-else-if="view === 'pick'" class="overflow-y-auto p-5 space-y-6">
                <LLMProviderTypePicker v-if="orgAdmin" :types="form.types" @select="form.startNew" />
                <div v-if="form.providers.length">
                    <div v-if="orgAdmin" class="mb-2 text-sm font-medium text-ink-2">{{ $t('settings.llms.form.existing') }}</div>
                    <div class="flex flex-wrap gap-2">
                        <button
                            v-for="provider in form.providers"
                            :key="provider.id"
                            type="button"
                            class="inline-flex items-center gap-2 rounded-lg border border-line px-3 py-1.5 text-sm text-ink-2 hover:bg-surface-muted"
                            @click="form.startEdit(provider)"
                        >
                            <LLMProviderIcon :provider="provider.provider_type" :icon="true" class="h-4 w-4" />
                            {{ provider.name }}
                        </button>
                    </div>
                </div>
            </div>

            <form v-else class="flex min-h-0 flex-1 flex-col" @submit.prevent="submit">
                <!-- Two columns that scroll on their own; one page on a phone. -->
                <div class="min-h-0 flex-1 overflow-y-auto md:grid md:grid-cols-[18rem_minmax(0,1fr)] md:overflow-hidden">
                    <section class="border-b border-line bg-surface-subtle p-5 md:border-b-0 md:border-e md:overflow-y-auto">
                        <LLMProviderConnectionFields :key="form.saved?.id || form.type" :form="form" />
                    </section>
                    <section class="space-y-6 p-5 md:overflow-y-auto">
                        <LLMProviderModelsTable :form="form" :can-add="orgAdmin">
                            <div v-if="isLiteLLM(form.type)" class="mb-3 space-y-3">
                                <LLMLiteLLMAutoSync v-if="form.saved" :provider="form.saved" :can-manage="orgAdmin" @updated="onAutoSyncUpdated" />
                                <LLMLiteLLMModelsPanel
                                    v-if="orgAdmin"
                                    :provider-id="form.saved?.id"
                                    :credentials="form.sentCreds()"
                                    :provider-name="form.name"
                                    @update:selection="form.proxySelection = $event"
                                    @loaded="form.proxyLoaded = true"
                                    @unloaded="form.proxyLoaded = false"
                                />
                            </div>
                        </LLMProviderModelsTable>
                        <LLMProviderManagers v-if="orgAdmin && form.saved && hasFeature('llm_access_control')" :provider-id="form.saved.id" />
                        <div v-if="orgAdmin && form.saved">
                            <button type="button" class="flex items-center gap-1.5 text-sm font-medium text-ink-2" :aria-expanded="dangerOpen" @click="dangerOpen = !dangerOpen">
                                <Icon name="heroicons:chevron-right" class="w-3.5 h-3.5 transition-transform rtl:-scale-x-100" :class="dangerOpen ? 'rotate-90 rtl:!scale-x-100' : ''" />
                                {{ $t('settings.llms.dangerZone') }}
                            </button>
                            <UButton v-if="dangerOpen" type="button" color="red" variant="soft" class="mt-3" data-testid="provider-delete" @click="remove">
                                {{ $t('settings.llms.form.deleteProvider') }}
                            </UButton>
                        </div>
                    </section>
                </div>

                <footer class="flex flex-wrap items-center gap-3 border-t border-line px-5 py-3">
                    <UTooltip :text="$t('onboarding.llm.chargesMayOccur')">
                        <UButton type="button" color="white" :loading="form.testing" :disabled="!form.canTest" data-testid="provider-test" @click="form.test()">
                            {{ form.testing ? $t('onboarding.llm.testing') : $t('onboarding.llm.testConnection') }}
                        </UButton>
                    </UTooltip>
                    <LLMProviderStatus :form="form" class="order-last basis-full sm:order-none sm:basis-0 sm:flex-1" />
                    <div class="ms-auto flex gap-2">
                        <UButton type="button" color="gray" variant="ghost" @click="open = false">{{ $t('settings.llms.cancel') }}</UButton>
                        <UButton type="submit" color="blue" :loading="form.saving" :disabled="!form.canSave" data-testid="provider-submit">{{ submitLabel }}</UButton>
                    </div>
                </footer>
            </form>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import { isLiteLLM } from '~/utils/llmProviderTypes'

const props = withDefaults(defineProps<{
    modelValue: boolean
    // Open on this provider's settings.
    editProviderId?: string | null
    // False for a provider manager: they edit their provider's settings and
    // turn its models on or off, but don't add models, delete the provider or
    // name managers (the backend refuses those too).
    orgAdmin?: boolean
}>(), { orgAdmin: true })
const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

const { hasFeature } = useEnterprise()
const toast = useToast()
const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

const open = computed({
    get: () => props.modelValue,
    set: value => emit('update:modelValue', value),
})

const form = useLlmProviderForm()
const loaded = form.load()
onMounted(() => loaded.catch(error => console.error('Failed to load LLM providers:', error)))

const view = computed(() => (form.type ? 'form' : 'pick'))
const ready = ref(false)
const dangerOpen = ref(false)

function back() {
    dangerOpen.value = false
    form.clear()
}

watch(() => [open.value, props.editProviderId] as const, async ([isOpen, id]) => {
    if (!isOpen) return
    ready.value = false
    back()
    await loaded
    // Models change from the page behind this dialog too.
    await form.loadProviders()
    const provider = id ? form.providers.find(p => p.id === id) : null
    if (provider && open.value) form.startEdit(provider)
    ready.value = true
}, { immediate: true })

const submitLabel = computed(() => {
    if (!form.isNew) return t('settings.llms.save')
    return isLiteLLM(form.type) && form.proxyModelCount
        ? t('settings.llms.litellm.add', { count: form.proxyModelCount })
        : t('settings.llms.addProvider')
})

function onAutoSyncUpdated(provider: any) {
    if (form.saved && provider) form.saved.additional_config = provider.additional_config
}

async function submit() {
    if (!form.canSave) return
    const result = await form.save()
    if (!result.ok) {
        toast.add({ title: t('onboarding.llm.failedSave'), description: result.error, color: 'red' })
        return
    }
    toast.add({ title: t(form.isNew ? 'settings.llms.form.added' : 'settings.llms.form.updated', { name: result.name || form.name }), color: 'green' })
    await syncProxySelection()
    open.value = false
}

// After a LiteLLM provider's settings are saved: re-read its proxy, add what
// was ticked, remove what was marked. The settings are saved either way, so a
// failed sync is reported on its own.
async function syncProxySelection() {
    if (!form.saved || !props.orgAdmin || !isLiteLLM(form.type) || !form.proxyLoaded) return
    const response = await useMyFetch(`/api/llm/providers/${form.saved.id}/litellm/sync`, {
        method: 'POST',
        body: { add_model_ids: form.proxySelection.add, remove_model_ids: form.proxySelection.remove },
    })
    if (response.status.value !== 'success') {
        toast.add({
            title: t('settings.llms.litellm.syncFailedAfterSave'),
            description: getErrorMessage((response.error as any)?.value || response.error, t('errors.generic')),
            color: 'amber',
        })
        return
    }
    const kept: string[] = (response.data.value as any)?.kept_defaults || []
    if (kept.length) toast.add({ title: t('settings.llms.litellm.keptDefaults', { models: kept.join(', ') }), color: 'amber' })
}

async function remove() {
    if (!form.saved || !confirm(t('settings.llms.form.deleteConfirm', { name: form.saved.name }))) return
    const response = await useMyFetch(`/api/llm/providers/${form.saved.id}`, { method: 'DELETE' })
    if (response.status.value === 'success') {
        toast.add({ title: t('settings.llms.form.deleted'), color: 'green' })
        open.value = false
        return
    }
    toast.add({
        title: t('settings.llms.form.deleteFailed'),
        description: getErrorMessage((response.error as any)?.value || response.error, t('errors.generic')),
        color: 'red',
    })
}
</script>
