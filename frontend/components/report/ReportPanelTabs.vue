<template>
	<!-- The side panel's permanent tabs, the same on a report and on a draft (/reports/new). -->
	<button
		v-for="tab in tabs"
		:key="tab.view"
		@click="emit('update:view', tab.view)"
		class="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg transition-colors"
		:class="view === tab.view
			? 'text-gray-900 dark:text-white bg-gray-100 dark:bg-gray-800'
			: 'text-ink-muted hover:text-ink-2'"
		:data-testid="`panel-tab-${tab.view}`"
	>
		<DataSourceIcon
			v-if="tab.view === 'agent' && agents.length === 1"
			:type="agents[0].type || agents[0].connections?.[0]?.type"
			:icon-token="agents[0].icon_token" :icon="agents[0].icon"
			class="h-3.5 flex-shrink-0"
		/>
		<Icon v-else :name="tab.icon" class="w-3.5 h-3.5" />
		{{ tab.label }}
	</button>
</template>

<script setup lang="ts">
type PanelTab = 'summary' | 'artifact' | 'agent'
const props = defineProps<{ view: string; agents: any[] }>()
const emit = defineEmits<{ (e: 'update:view', view: PanelTab): void }>()

const { t } = useI18n()
const tabs = computed<{ view: PanelTab; icon: string; label: string }[]>(() => [
	{ view: 'summary', icon: 'heroicons:queue-list', label: t('reportView.tabSummary') },
	{ view: 'artifact', icon: 'heroicons:chart-bar-square', label: t('reportView.tabDashboard') },
	{ view: 'agent', icon: 'heroicons:cog-6-tooth', label: props.agents.length > 1 ? t('reportView.tabAgents') : (props.agents[0]?.name || t('reportView.tabAgent')) },
])
</script>
