<template>
    <!-- A reader's per-chart runs (useDashboardRunJobs): how far they are,
         Stop while they run, "Run the rest" after a Stop. Charts that ended
         are already on screen; this only says what is still coming. -->
    <div v-if="visible"
         class="inline-flex items-center gap-2 max-w-full px-3 py-1.5 rounded-full border shadow-sm text-xs bg-white/95 dark:bg-gray-900/95 border-gray-200 dark:border-gray-700 text-gray-700 dark:text-gray-200"
         role="status" aria-live="polite" data-testid="chart-run-progress">
        <template v-if="jobs.running.value">
            <Spinner class="w-3.5 h-3.5 text-indigo-500 shrink-0" />
            <span class="whitespace-nowrap" data-testid="chart-run-progress-text">
                {{ jobs.total.value > 1 ? t('chartRuns.updating', { done: jobs.done.value, total: jobs.total.value }) : t('chartRuns.updatingOne') }}
            </span>
            <span class="relative h-1.5 w-20 rounded-full bg-gray-200 dark:bg-gray-700 overflow-hidden shrink-0" aria-hidden="true">
                <span class="absolute inset-y-0 start-0 bg-indigo-500 transition-all duration-300"
                      :style="{ width: `${pct}%` }" />
            </span>
            <button type="button" class="ms-1 font-medium text-gray-600 hover:text-red-600 dark:text-gray-300 disabled:opacity-50"
                    :disabled="jobs.stopping.value" data-testid="chart-run-stop" @click="jobs.stop()">
                {{ jobs.stopping.value ? t('chartRuns.stopping') : t('chartRuns.stop') }}
            </button>
        </template>
        <template v-else-if="jobs.stoppedPartWay.value">
            <Icon name="heroicons:pause-circle" class="w-4 h-4 text-gray-400 shrink-0" />
            <span class="whitespace-nowrap" data-testid="chart-run-progress-text">
                {{ t('chartRuns.updatedPart', { done: jobs.succeeded.value, total: jobs.total.value }) }}
            </span>
            <button type="button" class="ms-1 font-medium text-indigo-600 hover:text-indigo-800 dark:text-indigo-300"
                    data-testid="chart-run-rest" @click="jobs.runRest()">
                {{ t('chartRuns.runRest') }}
            </button>
            <button type="button" class="text-gray-400 hover:text-gray-600" :aria-label="t('common.close')" @click="dismissed = true">
                <Icon name="heroicons:x-mark" class="w-3.5 h-3.5" />
            </button>
        </template>
        <template v-else-if="notice">
            <Icon name="heroicons:clock" class="w-4 h-4 text-amber-500 shrink-0" />
            <span class="whitespace-nowrap">{{ notice }}</span>
            <button type="button" class="text-gray-400 hover:text-gray-600" :aria-label="t('common.close')" @click="dismissed = true">
                <Icon name="heroicons:x-mark" class="w-3.5 h-3.5" />
            </button>
        </template>
        <template v-else-if="showUpdated">
            <!-- Nothing to run: the reader's own charts are current (a
                 scheduled pre-run prepared them, or their last visit did). -->
            <Icon name="heroicons:check-circle" class="w-4 h-4 text-emerald-500 shrink-0" />
            <span class="whitespace-nowrap" data-testid="chart-run-updated">{{ t('chartRuns.updatedForYou', { time: updatedLabel }) }}</span>
        </template>
        <template v-else-if="jobs.failed.value.length">
            <Icon name="heroicons:exclamation-triangle" class="w-4 h-4 text-red-500 shrink-0" />
            <span class="whitespace-nowrap">{{ t('chartRuns.failedSome', { count: jobs.failed.value.length }) }}</span>
            <button type="button" class="text-gray-400 hover:text-gray-600" :aria-label="t('common.close')" @click="dismissed = true">
                <Icon name="heroicons:x-mark" class="w-3.5 h-3.5" />
            </button>
        </template>
    </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue';

const props = defineProps<{ jobs: ReturnType<typeof useDashboardRunJobs>; updatedAt?: Date | null }>();
const { t } = useI18n();
const { formatDate, formatTime, formatDateTime } = useFormatDate();
const dismissed = ref(false);

const pct = computed(() => {
    const total = props.jobs.total.value || 1;
    return Math.max(4, Math.round((props.jobs.done.value / total) * 100));
});

// Why nothing ran: the cooldown after a refresh, the connection busy, too many open.
const notice = computed(() => {
    const j = props.jobs;
    if (j.retryAfter.value) return t('chartRuns.tooMany', { seconds: j.retryAfter.value });
    const cool = j.skipped.value.find((s: any) => s.reason === 'cooldown');
    if (cool && !j.batch.value.length) return t('chartRuns.cooldown', { seconds: cool.retry_after || 60 });
    return null;
});

// A new run shows the bar again after a dismissal.
watch(() => props.jobs.running.value, (now) => { if (now) dismissed.value = false; });
watch(() => props.jobs.skipped.value, () => { dismissed.value = false; });

// "Updated for you at 08:12": said for a few seconds after the page opens
// when the reader's own charts need no run, then out of the way.
const UPDATED_SHOWN_MS = 8000;
const updatedShown = ref(true);
onMounted(() => { setTimeout(() => { updatedShown.value = false; }, UPDATED_SHOWN_MS); });
watch(() => props.jobs.running.value, (now) => { if (now) updatedShown.value = false; });
const showUpdated = computed(() => updatedShown.value && !!props.updatedAt && !props.jobs.batch.value.length
    && !props.jobs.failed.value.length);
const updatedLabel = computed(() => {
    const at = props.updatedAt;
    if (!at) return '';
    const sameDay = formatDate(at) === formatDate(new Date());
    return sameDay ? formatTime(at) : formatDateTime(at, { year: undefined });
});

const visible = computed(() => !dismissed.value && (props.jobs.running.value || props.jobs.stoppedPartWay.value
    || !!notice.value || showUpdated.value || props.jobs.failed.value.length > 0));
</script>
