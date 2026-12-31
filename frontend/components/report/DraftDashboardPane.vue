<template>
	<!-- The Dashboard tab of a draft: what ArtifactFrame shows in a conversation
	     with no dashboard. ArtifactFrame itself needs a report to load from; its
	     toolbar is drawn here with nothing yet to refresh. -->
	<div class="h-full w-full flex flex-col bg-white dark:bg-gray-900" data-testid="draft-dashboard-pane">
		<div class="flex-shrink-0 flex flex-wrap items-center justify-between gap-x-2 gap-y-2 px-4 py-2 bg-gradient-to-b from-cyan-50/50 dark:from-cyan-900/10 to-white dark:to-gray-900 border-b border-gray-200 dark:border-gray-700/60">
			<div class="flex items-center gap-3 min-w-0 grow basis-52">
				<UTooltip :text="$t('artifactFrame.backToChat')">
					<button :aria-label="$t('artifactFrame.backToChat')" class="hover:bg-gray-100 dark:hover:bg-gray-700 p-1 rounded" @click="emit('close')">
						<Icon name="heroicons:x-mark" class="w-4 h-4 text-gray-500 dark:text-gray-400" />
					</button>
				</UTooltip>
				<span class="text-xs text-ink-muted italic">No artifacts yet</span>
			</div>
			<div class="flex items-center justify-end gap-2 ms-auto shrink-0">
				<button v-for="b in toolbar" :key="b.icon" type="button" disabled :aria-label="b.label" class="p-1.5 rounded disabled:opacity-50 disabled:cursor-not-allowed">
					<Icon :name="b.icon" class="w-3.5 h-3.5 text-gray-500 dark:text-gray-400" />
				</button>
			</div>
		</div>
		<div class="flex-1 min-h-0 relative">
			<div class="absolute inset-0 flex items-center justify-center overflow-y-auto py-8">
				<DashboardStart :chart-count="0" :ensure-report="ensureReport"
					@brought="(versionId, reportId, dashboardId) => emit('brought', versionId, reportId, dashboardId)" />
			</div>
		</div>
	</div>
</template>

<script setup lang="ts">
import DashboardStart from '~/components/dashboard/DashboardStart.vue'

defineProps<{ ensureReport: () => Promise<string | null> }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'brought', versionId: string | null, reportId: string, dashboardId: string): void }>()

const { t } = useI18n()
const toolbar = computed(() => [
	{ icon: 'lucide:database-backup', label: t('artifactFrame.refreshData') },
	{ icon: 'lucide:refresh-cw', label: t('artifactFrame.reloadArtifact') },
	{ icon: 'heroicons:ellipsis-horizontal', label: t('artifactFrame.more') },
])
</script>
