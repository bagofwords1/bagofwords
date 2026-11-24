<template>
    <div>
        <ModelTrainingSettings />
        <LLMsComponent v-if="useCanAny('manage_llm','llm_provider')" :organization="organization" />
    </div>
</template>

<script setup lang="ts">
import ModelTrainingSettings from '~/components/training/ModelTrainingSettings.vue'
const { organization } = useOrganization()
// Org LLM admins, or managers of at least one provider (the page then shows
// only their providers; the backend scopes every call).
definePageMeta({ auth: true, anyOf: [{ permission: 'manage', resourceType: 'data_source' }, 'manage_llm', { permission: 'manage_llm', resourceType: 'llm_provider' }] })
</script> 