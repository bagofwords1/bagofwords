<template>
    <!-- Chart run jobs of a dashboard, newest first, with the queries each
         sent (GET {base}/runs/history). Editors and the owner see every
         reader's; others their own. -->
    <UModal v-model="open" :ui="{ width: 'sm:max-w-5xl' }">
        <div class="p-5" data-testid="run-job-history">
            <div class="flex items-start justify-between gap-3 mb-3">
                <div>
                    <h3 class="text-base font-semibold text-gray-900 dark:text-gray-100">{{ t('chartRuns.history.title') }}</h3>
                    <p class="text-xs text-gray-500 mt-0.5">
                        {{ everyone ? t('chartRuns.history.subtitleAll') : t('chartRuns.history.subtitleMine') }}
                    </p>
                </div>
                <div class="flex items-center gap-2">
                    <UButton size="xs" color="gray" variant="soft" icon="i-heroicons-arrow-path" :loading="loading"
                             @click="load(true)">{{ t('chartRuns.history.refresh') }}</UButton>
                    <UButton size="xs" color="gray" variant="ghost" icon="i-heroicons-x-mark" :aria-label="t('common.close')"
                             @click="open = false" />
                </div>
            </div>
            <div v-if="!items.length && !loading" class="text-sm text-gray-500 py-10 text-center">
                {{ t('chartRuns.history.empty') }}
            </div>
            <div v-else class="max-h-[65vh] overflow-auto border border-gray-100 dark:border-gray-800 rounded-lg">
                <table class="w-full text-xs">
                    <thead class="sticky top-0 bg-gray-50 dark:bg-gray-800 text-gray-500">
                        <tr class="text-start">
                            <th class="px-3 py-2 text-start font-medium">{{ t('chartRuns.history.when') }}</th>
                            <th class="px-3 py-2 text-start font-medium">{{ t('chartRuns.history.chart') }}</th>
                            <th v-if="everyone" class="px-3 py-2 text-start font-medium">{{ t('chartRuns.history.who') }}</th>
                            <th class="px-3 py-2 text-start font-medium">{{ t('chartRuns.history.status') }}</th>
                            <th class="px-3 py-2 text-start font-medium">{{ t('chartRuns.history.trigger') }}</th>
                            <th class="px-3 py-2 text-end font-medium">{{ t('chartRuns.history.waited') }}</th>
                            <th class="px-3 py-2 text-end font-medium">{{ t('chartRuns.history.took') }}</th>
                            <th class="px-3 py-2 text-end font-medium">{{ t('chartRuns.history.rows') }}</th>
                            <th class="px-3 py-2 text-end font-medium">{{ t('chartRuns.history.queries') }}</th>
                        </tr>
                    </thead>
                    <tbody>
                        <template v-for="item in items" :key="item.id">
                            <tr class="border-t border-gray-100 dark:border-gray-800 hover:bg-gray-50/60 dark:hover:bg-gray-800/40 cursor-pointer"
                                data-testid="run-job-row" @click="toggle(item.id)">
                                <td class="px-3 py-2 whitespace-nowrap text-gray-500"><bdi>{{ when(item.queued_at) }}</bdi></td>
                                <td class="px-3 py-2 text-gray-800 dark:text-gray-200" dir="auto">{{ item.chart || '—' }}</td>
                                <td v-if="everyone" class="px-3 py-2 text-gray-600 dark:text-gray-300 whitespace-nowrap" dir="auto">
                                    {{ item.user?.name || item.user?.email || '—' }}
                                    <span v-if="item.executed_as" class="text-gray-400">· {{ item.executed_as === 'creator' ? t('chartRuns.history.asCreator') : t('chartRuns.history.asViewer') }}</span>
                                </td>
                                <td class="px-3 py-2 whitespace-nowrap">
                                    <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded" :class="badge(item)">
                                        {{ statusLabel(item) }}
                                    </span>
                                    <div v-if="reasonLabel(item)" class="text-2xs text-gray-400 mt-0.5">{{ reasonLabel(item) }}</div>
                                </td>
                                <td class="px-3 py-2 text-gray-500 whitespace-nowrap">{{ triggerLabel(item.trigger) }}</td>
                                <td class="px-3 py-2 text-end tabular-nums text-gray-500"><bdi dir="ltr">{{ secs(item.wait_ms) }}</bdi></td>
                                <td class="px-3 py-2 text-end tabular-nums"><bdi dir="ltr">{{ secs(item.duration_ms) }}</bdi></td>
                                <td class="px-3 py-2 text-end tabular-nums">{{ item.rows ?? '—' }}</td>
                                <td class="px-3 py-2 text-end tabular-nums">{{ item.queries?.length || 0 }}</td>
                            </tr>
                            <tr v-if="expanded[item.id]" class="bg-gray-50/70 dark:bg-gray-800/30">
                                <td :colspan="everyone ? 9 : 8" class="px-4 py-2">
                                    <div v-if="item.error" class="text-red-600 dark:text-red-400 mb-1.5 whitespace-pre-wrap" dir="auto">{{ item.error }}</div>
                                    <div v-for="q in item.queries" :key="q.id" class="flex gap-4 text-2xs text-gray-500 font-mono">
                                        <span>{{ q.id.slice(0, 8) }}</span>
                                        <span>{{ q.status }}</span>
                                        <span>{{ t('chartRuns.history.waited') }} <bdi dir="ltr">{{ secs(q.queued_ms) }}</bdi></span>
                                        <span>{{ t('chartRuns.history.took') }} <bdi dir="ltr">{{ secs(q.duration_ms) }}</bdi></span>
                                        <span v-if="q.rows != null">{{ q.rows }} {{ t('chartRuns.history.rows').toLowerCase() }}</span>
                                        <span v-if="q.cancel_outcome">{{ q.cancel_outcome }}</span>
                                    </div>
                                    <div class="text-2xs text-gray-400 font-mono mt-1" dir="ltr">job {{ item.id }} · attempts {{ item.attempts }}</div>
                                </td>
                            </tr>
                        </template>
                    </tbody>
                </table>
                <div v-if="hasMore" class="p-2 text-center border-t border-gray-100 dark:border-gray-800">
                    <UButton size="xs" color="gray" variant="ghost" :loading="loading" @click="load(false)">
                        {{ t('chartRuns.history.loadMore') }}
                    </UButton>
                </div>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
const props = defineProps<{ modelValue: boolean; base: string | null }>();
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void }>();
const { t, locale } = useI18n();

const open = computed({ get: () => props.modelValue, set: (v) => emit('update:modelValue', v) });
const items = ref<any[]>([]);
const everyone = ref(false);
const loading = ref(false);
const hasMore = ref(false);
const expanded = ref<Record<string, boolean>>({});
const PAGE = 100;

async function load(reset: boolean) {
    if (!props.base) return;
    loading.value = true;
    try {
        const query: Record<string, any> = { limit: PAGE };
        if (!reset && items.value.length) query.before = items.value[items.value.length - 1].queued_at;
        const { data } = await useMyFetch(`${props.base}/runs/history`, { method: 'GET', query } as any);
        const body = (data.value || {}) as any;
        everyone.value = !!body.everyone;
        const page = body.items || [];
        items.value = reset ? page : [...items.value, ...page];
        hasMore.value = page.length === PAGE;
    } finally {
        loading.value = false;
    }
}

watch(open, (v) => { if (v) load(true); });

function toggle(id: string) { expanded.value = { ...expanded.value, [id]: !expanded.value[id] }; }
function secs(ms: number | null | undefined) {
    if (ms == null) return '—';
    return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`;
}
function when(iso: string | null) {
    if (!iso) return '—';
    const d = new Date(iso.endsWith('Z') ? iso : `${iso}Z`);
    return d.toLocaleString(locale.value, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}
function statusLabel(item: any) {
    const key = item.status === 'succeeded' && item.result_status && item.result_status !== 'success' ? item.result_status : item.status;
    return t(`chartRuns.history.statuses.${key}`);
}
function reasonLabel(item: any) {
    const r = item.cancel_reason;
    if (!r) return null;
    const key = `chartRuns.history.reasons.${r}`;
    const s = t(key);
    return s === key ? r : s;
}
function triggerLabel(trigger: string) {
    const key = `chartRuns.history.triggers.${trigger}`;
    const s = t(key);
    return s === key ? trigger : s;
}
function badge(item: any) {
    if (item.status === 'running' || item.status === 'queued') return 'bg-indigo-50 text-indigo-700 dark:bg-indigo-900/40 dark:text-indigo-200';
    if (item.status === 'failed' || item.result_status === 'error') return 'bg-red-50 text-red-700 dark:bg-red-900/40 dark:text-red-200';
    if (item.status === 'cancelled' || item.status === 'superseded') return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300';
    return 'bg-emerald-50 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-200';
}
</script>
