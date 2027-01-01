<template>
  <!-- The caller's watches of this conversation, in its summary: how each one
       stands, and its latest checks when opened. -->
  <section v-if="mine.length" data-testid="summary-watches">
    <h3 class="mb-2 text-xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('chatSummary.watches') }}</h3>
    <ul class="space-y-1.5">
      <li v-for="w in mine" :key="w.id" class="rounded-lg border border-line bg-surface shadow-sm" :data-testid="`summary-watch-${w.id}`">
        <button type="button" class="flex w-full items-center gap-2.5 px-3 py-2.5 text-start" :aria-expanded="openId === w.id" @click="toggle(w)">
          <Icon name="heroicons-eye" class="h-4 w-4 shrink-0 text-ink-muted" />
          <span class="min-w-0 flex-1">
            <span class="flex items-center gap-2"><span dir="auto" class="truncate text-sm text-ink">{{ w.title }}</span><WatchStatus :status="w.status" /></span>
            <span class="mt-0.5 block text-2xs text-ink-muted"><span>{{ ruleText(w.rule, t) }}</span> · {{ scheduleText(w) }}</span>
          </span>
          <span class="max-w-[8rem] shrink-0 truncate text-sm font-semibold text-ink nums"><bdi>{{ headlineValue(w.rule, w.last_value, t) }}</bdi></span>
          <Icon :name="openId === w.id ? 'heroicons-chevron-up' : 'heroicons-chevron-down'" class="h-3 w-3 shrink-0 text-ink-muted" />
        </button>
        <div v-if="openId === w.id" class="border-t border-line px-3 py-3">
          <p v-if="!checks.length" class="text-xs text-ink-muted">{{ $t('watches.neverChecked') }}</p>
          <WatchChart :rule="w.rule" :checks="checks" />
          <ul v-if="checks.length" class="mt-3 text-xs">
            <li v-for="c in checks.slice(0, 5)" :key="c.id" class="flex items-center gap-3 border-t border-line py-1.5" data-testid="summary-watch-check">
              <span class="text-ink-muted nums">{{ formatDateTime(c.checked_at) }}</span>
              <span class="min-w-0 flex-1 truncate text-ink"><bdi>{{ headlineValue(w.rule, c.value, t) || '—' }}</bdi></span>
              <WatchStatus v-if="c.status !== 'normal'" :status="c.status" />
            </li>
          </ul>
          <div class="mt-3 flex flex-wrap items-center gap-3">
            <WatchRunPrompt v-if="w.can_run_prompt" :watch="w" @started="load" />
            <NuxtLink :to="`/automations?tab=watches&watch=${w.id}`" class="text-xs text-blue-600 hover:underline dark:text-blue-400">{{ $t('watches.open') }}</NuxtLink>
          </div>
        </div>
      </li>
    </ul>
  </section>
</template>

<script setup lang="ts">
import WatchChart from '~/components/watches/WatchChart.vue'
import WatchRunPrompt from '~/components/watches/WatchRunPrompt.vue'
import WatchStatus from '~/components/watches/WatchStatus.vue'
import { headlineValue, ruleText } from '~/utils/watches'

const props = defineProps<{ reportId: string }>()
const { t } = useI18n()
const { watchesOf, load, follow, request } = useWatches()
const scheduleText = useWatchSchedule()
const { formatDateTime } = useFormatDate()

const mine = computed(() => watchesOf(props.reportId))
const openId = ref('')
const checks = ref<any[]>([])

async function toggle(w: any) {
  openId.value = openId.value === w.id ? '' : w.id
  checks.value = []
  if (openId.value) await loadChecks()
}
async function loadChecks() {
  const id = openId.value
  try {
    const rows = (await request<any>(`/watches/${id}/checks?limit=30`))?.checks || []
    if (openId.value === id) checks.value = rows
  } catch { /* the watch itself still shows */ }
}

onMounted(() => load().catch(() => {}))
follow()
watch(() => mine.value.find((w) => w.id === openId.value)?.last_checked_at, (now, before) => { if (now && before) loadChecks() })
</script>
