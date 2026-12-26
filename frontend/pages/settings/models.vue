<template>
    <div>
        <nav v-if="canManageModels" class="mb-6 flex gap-6 border-b border-line text-sm font-medium">
            <NuxtLink v-for="tab in tabs" :key="tab.label" :to="tab.to" :aria-current="tab.active ? 'page' : undefined"
                class="-mb-px flex items-center gap-2 border-b-2 pb-3"
                :class="tab.active ? 'border-blue-600 text-blue-600 dark:text-blue-400' : 'border-transparent text-ink-muted hover:text-ink'">
                <UIcon :name="tab.icon" class="size-4" />{{ tab.label }}
            </NuxtLink>
        </nav>
        <ModelTrainingSettings v-if="training" />
        <LLMsComponent v-else :organization="organization" />
    </div>
</template>

<script setup lang="ts">
import ModelTrainingSettings from '~/components/training/ModelTrainingSettings.vue'
const { organization } = useOrganization()
const { t } = useI18n()
const route = useRoute()
const canManageModels = computed(() => useCanAny('manage_llm', 'llm_provider'))
const training = computed(() => !canManageModels.value || route.query.tab === 'training')
const tabs = computed(() => [
    { label: t('monitoring.cost.tabModels'), icon: 'i-heroicons-cube', to: '/settings/models', active: !training.value },
    { label: t('modelTraining.title'), icon: 'i-heroicons-chart-bar', to: '/settings/models?tab=training', active: training.value },
])
// Org LLM admins, or managers of at least one provider (the page then shows
// only their providers; the backend scopes every call).
definePageMeta({ auth: true, anyOf: [{ permission: 'manage', resourceType: 'data_source' }, 'manage_llm', { permission: 'manage_llm', resourceType: 'llm_provider' }] })
</script> 