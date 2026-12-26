<template>
    <LLMsComponent :organization="organization" />
</template>

<script setup lang="ts">
const { organization } = useOrganization()
const route = useRoute()
if (route.query.tab === 'training') await navigateTo({ path: '/agents/models', query: { run: route.query.run } }, { replace: true })
definePageMeta({ auth: true, anyOf: ['manage_llm', { permission: 'manage_llm', resourceType: 'llm_provider' }] })
</script>
