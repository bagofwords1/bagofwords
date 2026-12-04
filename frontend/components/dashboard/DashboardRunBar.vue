<template>
    <!-- A thin line on the dashboard's top edge while its charts update
         (useDashboardRunJobs). It fills as charts finish, completes, then
         fades out; nothing shows when no chart is running. The count, Stop
         and anything needing an action stay in DashboardRunProgress. -->
    <div v-if="shown"
         class="pointer-events-none absolute top-0 inset-x-0 z-40 h-0.5 overflow-hidden transition-opacity duration-500 ease-out"
         :class="finishing ? 'opacity-0' : 'opacity-100'"
         role="progressbar" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="pct"
         :aria-label="t('chartRuns.barLabel')" data-testid="chart-run-bar">
        <div class="relative h-full rounded-e-full bg-gradient-to-r from-indigo-400 to-indigo-600 dark:from-indigo-500 dark:to-indigo-300 transition-[width] duration-500 ease-out"
             :style="{ width: `${pct}%` }">
            <span class="bow-run-bar-sheen absolute inset-y-0 end-0 w-24 motion-reduce:hidden" aria-hidden="true" />
        </div>
    </div>
</template>

<script setup lang="ts">
const props = defineProps<{ jobs: ReturnType<typeof useDashboardRunJobs> }>();
const { t } = useI18n();

const shown = ref(false);
const finishing = ref(false);
let hideTimer: ReturnType<typeof setTimeout> | null = null;

// Never empty while running (a run of one chart still shows it started),
// full once the last chart has ended.
const pct = computed(() => {
    if (finishing.value) return 100;
    const total = props.jobs.total.value;
    if (!total) return 8;
    return Math.min(96, Math.max(8, Math.round((props.jobs.done.value / total) * 100)));
});

watch(() => props.jobs.running.value, (running) => {
    if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
    if (running) {
        finishing.value = false;
        shown.value = true;
    } else if (shown.value) {
        // Fill to the end, then fade: the reader sees it complete.
        finishing.value = true;
        hideTimer = setTimeout(() => { shown.value = false; finishing.value = false; hideTimer = null; }, 700);
    }
}, { immediate: true });

onBeforeUnmount(() => { if (hideTimer) clearTimeout(hideTimer); });
</script>

<style scoped>
.bow-run-bar-sheen {
    background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.7), transparent);
    animation: bow-run-bar-sheen 1.4s ease-in-out infinite;
}
@keyframes bow-run-bar-sheen {
    0% { transform: translateX(-100%); opacity: 0; }
    50% { opacity: 1; }
    100% { transform: translateX(100%); opacity: 0; }
}
/* Right to left the line grows from the right: the sheen runs leftwards. */
:global([dir="rtl"]) .bow-run-bar-sheen { animation-direction: reverse; }
</style>
