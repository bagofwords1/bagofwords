<template>
    <!-- How the published dashboard's data stands, for those who may refresh
         it (its "publish" capability; refretry01): when it last refreshed
         successfully, a failure with the query it stopped in, a retry that
         waits, and Refresh now -- the schedule stays as it is. Readers keep
         seeing the last good data until a refresh succeeds whole. -->
    <UPopover v-if="loaded" :popper="{ placement: 'bottom-end' }" data-testid="published-refresh-status">
        <UButton :color="state === 'failed' ? 'red' : 'gray'" variant="soft" size="sm"
            :ui="{ rounded: 'rounded-full' }" data-testid="published-refresh-chip"
            :aria-label="t('dashboardCollab.freshness.title')">
            <Spinner v-if="state === 'refreshing'" class="w-3.5 h-3.5" />
            <Icon v-else-if="state === 'failed'" name="heroicons:exclamation-triangle" class="w-4 h-4" />
            <Icon v-else name="heroicons:clock" class="w-4 h-4" />
            <span class="hidden sm:inline text-xs font-medium">{{ chipText }}</span>
        </UButton>
        <template #panel>
            <div class="w-80 p-3.5 space-y-2.5 text-sm" data-testid="published-refresh-panel">
                <p class="text-xs font-semibold uppercase tracking-wide text-ink-muted">{{ t('dashboardCollab.freshness.title') }}</p>
                <p class="text-gray-900 dark:text-gray-100" data-testid="published-refresh-last-success">
                    {{ lastRun?.at ? t('dashboardCollab.freshness.lastSuccess', { time: formatDateTime(lastRun.at) })
                        : t('dashboardCollab.freshness.never') }}
                </p>
                <div v-if="state === 'failed' && lastRun?.error" data-testid="published-refresh-error"
                    class="flex items-start gap-2 rounded-md bg-red-50 dark:bg-red-950/30 px-2.5 py-2 text-xs leading-relaxed text-red-800 dark:text-red-300">
                    <Icon name="heroicons:exclamation-circle" class="w-4 h-4 shrink-0 mt-px" />
                    <span class="min-w-0 break-words">
                        <span class="font-semibold block">{{ t('dashboardCollab.freshness.failed') }}</span>
                        <!-- "<query or connection>: <reason>", isolated so a Hebrew name
                             does not turn an English reason around. -->
                        <bdi>{{ lastRun.error }}</bdi>
                    </span>
                </div>
                <p v-if="retryText" class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300"
                    data-testid="published-refresh-retry-waiting">
                    <Icon name="heroicons:clock" class="w-3.5 h-3.5 shrink-0" />{{ retryText }}
                </p>
                <p class="text-xs text-ink-muted">{{ t('dashboardCollab.freshness.kept') }}</p>
                <div class="flex items-center justify-between gap-2 pt-1">
                    <UButton size="xs" color="gray" variant="link" :padded="false" data-testid="published-refresh-history"
                        @click="historyOpen = true">
                        {{ t('dashboardCollab.freshness.allRefreshes') }}
                    </UButton>
                    <UButton size="xs" :color="state === 'failed' ? 'red' : 'primary'" icon="i-heroicons-arrow-path"
                        :loading="starting || state === 'refreshing'" :disabled="starting || state === 'refreshing'"
                        data-testid="published-refresh-now" @click="refreshNow">
                        {{ state === 'refreshing' ? t('dashboardCollab.freshness.refreshing')
                            : state === 'failed' ? t('dashboardCollab.freshness.retryNow') : t('dashboardCollab.freshness.refreshNow') }}
                    </UButton>
                </div>
            </div>
        </template>
    </UPopover>
    <UModal v-model="historyOpen" :ui="{ width: 'sm:max-w-3xl' }">
        <div class="p-4" data-testid="published-refresh-history-modal">
            <div class="flex items-center justify-between mb-3">
                <h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">{{ t('dashboardCollab.refreshes.tab') }}</h3>
                <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark" size="xs" :aria-label="t('common.close')"
                    @click="historyOpen = false" />
            </div>
            <HistoryRefreshes :dashboard-id="dashboardId" :active="historyOpen" can-refresh expand-failure
                @refreshed="onEnded" />
        </div>
    </UModal>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import HistoryRefreshes from '~/components/dashboard/history/HistoryRefreshes.vue'

const props = defineProps<{ dashboardId: string }>()
// `refreshed`: a refresh of the published rows succeeded -- the page loads them.
const emit = defineEmits<{ (e: 'refreshed', at: string | null): void }>()
const { t } = useI18n()
const toast = useToast()
const { formatDateTime } = useFormatDate()
const { getErrorMessage } = useErrorMessage()

type LastRun = { at: string | null; status: 'success' | 'failed' | null; error: string | null; refreshing?: boolean;
    retry_attempt?: number | null; retry_max?: number | null; retry_at?: string | null }
const lastRun = ref<LastRun | null>(null)
const loaded = ref(false)
const starting = ref(false)
const historyOpen = ref(false)

async function load() {
    const id = props.dashboardId
    try {
        const { data, error } = await useMyFetch(`/artifacts/${encodeURIComponent(id)}/publish`)
        if (id !== props.dashboardId || error.value) return
        const body = (data.value || {}) as any
        if (!body.published) { loaded.value = false; return }
        lastRun.value = body.last_run || null
        loaded.value = true
    } catch { /* not shown */ }
}

const state = computed<'refreshing' | 'failed' | 'ok'>(() => {
    if (lastRun.value?.refreshing) return 'refreshing'
    if (lastRun.value?.status === 'failed') return 'failed'
    return 'ok'
})
const retryText = computed(() => {
    const r = lastRun.value
    if (!r?.retry_at || !r.retry_attempt) return ''
    return t('dashboardCollab.refreshes.retryWaiting', { n: r.retry_attempt, max: r.retry_max, at: formatDateTime(r.retry_at) })
})
const asOf = computed(() => lastRun.value?.at
    ? t('dashboardCollab.freshness.asOf', { time: formatDateTime(lastRun.value.at) })
    : t('dashboardCollab.freshness.never'))
const chipText = computed(() => {
    if (state.value === 'refreshing') return t('dashboardCollab.freshness.refreshing')
    if (state.value === 'failed') return t('dashboardCollab.freshness.failed')
    return asOf.value
})

async function refreshNow() {
    if (starting.value) return
    starting.value = true
    try {
        const { error } = await useMyFetch(`/artifacts/${encodeURIComponent(props.dashboardId)}/refresh?background=true`,
            { method: 'POST' })
        if (error.value) throw error.value
        toast.add({ title: t('dashboardCollab.refreshes.started'), color: 'blue' })
        await load()
        follow()
    } catch (e: any) {
        toast.add({ title: t('dashboardCollab.refreshes.refreshFailed'), description: getErrorMessage(e), color: 'red' })
        await load()
    } finally {
        starting.value = false
    }
}

// While a refresh runs, its outcome is followed; a success reloads the page's
// data (the rows changed together, never one chart at a time).
let timer: ReturnType<typeof setTimeout> | null = null
function follow() {
    if (timer) clearTimeout(timer)
    timer = setTimeout(async () => {
        timer = null
        const before = lastRun.value?.at
        await load()
        if (state.value === 'refreshing') return follow()
        onEnded(before)
    }, 2500)
}
function onEnded(before?: string | null) {
    if (lastRun.value?.status === 'success' && lastRun.value.at && lastRun.value.at !== before) {
        toast.add({ title: t('dashboardCollab.freshness.done'), color: 'green' })
        emit('refreshed', lastRun.value.at)
    } else if (before === undefined) {
        load().then(() => { if (lastRun.value?.status === 'success') emit('refreshed', lastRun.value.at) })
    }
}
watch(() => props.dashboardId, () => { lastRun.value = null; loaded.value = false; load() }, { immediate: true })
watch(state, (now) => { if (now === 'refreshing' && !timer) follow() })
onBeforeUnmount(() => { if (timer) clearTimeout(timer) })
defineExpose({ load })
</script>
