<template>
    <div data-testid="sandbox-page">
        <!-- Sub-page navigation (Sandboxes, Computes, Environments, Settings) lives in the
             admin sidebar under "Sandbox"; the selected one is ?tab=<key>. -->
        <SandboxSandboxes v-if="activeTab === 'sandboxes'" />
        <SandboxComputes v-else-if="activeTab === 'computes'" />
        <SandboxEnvironments v-else-if="activeTab === 'environments'" />
        <SandboxSettings v-else-if="activeTab === 'settings'" />
    </div>
</template>

<script setup lang="ts">
import { useAdminNav } from '~/composables/useAdminNav'
import SandboxSandboxes from '~/components/sandbox/SandboxSandboxes.vue'
import SandboxComputes from '~/components/sandbox/SandboxComputes.vue'
import SandboxEnvironments from '~/components/sandbox/SandboxEnvironments.vue'
import SandboxSettings from '~/components/sandbox/SandboxSettings.vue'

const route = useRoute()
const { visibleItems } = useAdminNav()

const visibleTabs = computed(() =>
    visibleItems.value.find(item => item.name === 'sandbox')?.children || []
)
const activeTab = computed(() => {
    const requested = String(route.query.tab || '')
    const tabs = visibleTabs.value
    return tabs.find(tab => tab.key === requested)?.key || tabs[0]?.key || 'sandboxes'
})

definePageMeta({
    permissions: ['manage_sandboxes'],
})
</script>
