<template>
    <!-- A thin line on the dashboard's top edge while its charts update
         (useDashboardRunJobs). It fills as charts finish, completes, then
         fades out; nothing shows when no chart is running. The count, Stop
         and anything needing an action stay in DashboardRunProgress. -->
    <div v-if="shown"
         class="pointer-events-none absolute top-0 inset-x-0 z-40 h-0.5 overflow-hidden transition-opacity duration-500 ease-out"
         :class="fading ? 'opacity-0' : 'opacity-100'"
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
const fading = ref(false);
let timers: ReturnType<typeof setTimeout>[] = [];
const clearTimers = () => { timers.forEach(clearTimeout); timers = []; };

// Never empty while running (a run of one chart still shows it started),
// full once the last chart has ended.
const pct = computed(() => {
    if (finishing.value) return 100;
    const total = props.jobs.total.value;
    if (!total) return 8;
    return Math.min(96, Math.max(8, Math.round((props.jobs.done.value / total) * 100)));
});

watch(() => props.jobs.running.value, (running) => {
    clearTimers();
    if (running) {
        finishing.value = false;
        fading.value = false;
        shown.value = true;
    } else if (shown.value) {
        // Fill to the end, hold a moment, then fade: the reader sees it complete.
        finishing.value = true;
        timers.push(setTimeout(() => { fading.value = true; }, 600));
        timers.push(setTimeout(() => { shown.value = false; finishing.value = false; fading.value = false; }, 1100));
    }
}, { immediate: true });

onBeforeUnmount(clearTimers);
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
