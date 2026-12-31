// The caller's watches, the shared ones they have not turned on, and the
// organization's limits. One shared state, so a result's "Watching" label,
// the Watches tab and the invite bar agree.
import type { WatchRule } from '~/utils/watches'

export interface WatchSettings {
  enabled: boolean; min_interval_minutes: number; shared_min_interval_minutes: number
  max_active: number; history_days: number; timezone: string; can_share: boolean
}
export interface WatchFormRequest {
  /** What to copy the query from; none = pick a saved query first. */
  source: { step_id?: string; entity_id?: string; watch_id?: string } | null
  title?: string
  /** An existing watch to edit. */
  watch?: any
  onSaved?: (watch: any) => void
}

let loading: Promise<void> | null = null
let followers = 0
let timer: ReturnType<typeof setInterval> | null = null

export function useWatches() {
  const watches = useState<any[]>('watches', () => [])
  const invites = useState<any[]>('watchInvites', () => [])
  const settings = useState<WatchSettings | null>('watchSettings', () => null)
  const form = useState<WatchFormRequest | null>('watchForm', () => null)
  const { getErrorMessage } = useErrorMessage()
  const toast = useToast()
  const { t } = useI18n()

  async function request<T = any>(path: string, method = 'GET', body?: any): Promise<T> {
    const res = await useMyFetch(path, { method: method as any, ...(body !== undefined ? { body } : {}) })
    if ((res as any).error?.value) throw (res as any).error.value
    return res.data.value as T
  }

  /** A change the person asked for: the refusal's own words on failure. */
  async function act<T = any>(path: string, method: string, body?: any): Promise<T | null> {
    try {
      return await request<T>(path, method, body)
    } catch (e: any) {
      toast.add({ title: t('watches.saveFailed'), description: getErrorMessage(e, ''), color: 'red' })
      return null
    }
  }

  async function load() {
    const data = await request<any>('/watches')
    watches.value = data?.watches || []
    invites.value = data?.invites || []
    settings.value = data?.settings || null
  }

  /** Once per page load, however many results ask. */
  function ensure() {
    if (!settings.value && !loading) loading = load().catch(() => {}).finally(() => { loading = null })
    return loading || Promise.resolve()
  }

  /** Checks go on while a watch is on screen: one refresh a minute for all that show one. */
  function follow() {
    onMounted(() => {
      if (++followers > 1) return
      timer = setInterval(() => {
        if (!document.hidden && watches.value.some((w) => w.is_active)) load().catch(() => {})
      }, 60_000)
    })
    onBeforeUnmount(() => {
      if (--followers > 0 || !timer) return
      clearInterval(timer)
      timer = null
    })
  }

  const enabled = computed(() => !!settings.value?.enabled)
  const watchOnStep = (stepId?: string | null) =>
    (stepId && watches.value.find((w) => String(w.source?.step_id || '') === String(stepId))) || null

  /** Those made in a conversation, or whose prompt runs in it. */
  const watchesOf = (reportId: string) =>
    watches.value.filter((w) => [w.source?.report_id, w.run_report?.id].some((id) => id && String(id) === String(reportId)))

  function replace(watch: any) {
    const rest = watches.value.filter((w) => w.id !== watch.id)
    const at = watches.value.findIndex((w) => w.id === watch.id)
    if (watch.is_draft) return
    if (at < 0) watches.value = [watch, ...rest]
    else watches.value = watches.value.map((w) => (w.id === watch.id ? watch : w))
  }

  const openForm = (req: WatchFormRequest) => { form.value = req }

  return { watches, invites, settings, enabled, form, request, act, load, ensure, follow, watchOnStep, watchesOf, replace, openForm }
}

/** "Every 30 minutes", "Every 2 hours" or the daily time. */
export function useWatchSchedule() {
  const { t } = useI18n()
  const { getCronLabel } = useCronLabel()
  return (w: { interval_minutes?: number | null; cron_schedule?: string | null; personal_time?: string | null }): string => {
    const n = w.interval_minutes
    if (n) {
      if (n === 60) return t('watches.everyHour')
      return n % 60 === 0 ? t('scheduled.everyHours', { n: n / 60 }) : t('scheduled.everyMinutes', { n })
    }
    let cron = w.cron_schedule || ''
    if (w.personal_time && cron) {
      const [h, m] = w.personal_time.split(':').map(Number)
      cron = [m, h, ...cron.split(' ').slice(2)].join(' ')
    }
    return getCronLabel(cron, null)
  }
}

/** Continue in chat: in the conversation the data came from, else a new one. */
export function useWatchChat() {
  const router = useRouter()
  return (text: string, reportId?: string | null) => {
    if (!reportId) return router.push({ path: '/reports/new', query: { prompt: text } })
    setComposerPrefill(reportId, text)
    return router.push({ path: `/reports/${reportId}`, query: { prefill: '1' } })
  }
}

export const defaultWatchCondition = (columns: { name: string; type: string }[]): WatchRule['conditions'][number] | null => {
  const c = columns.find((x) => x.type === 'number') || columns.find((x) => x.type === 'bool')
    || columns.find((x) => x.type === 'date') || columns[0]
  if (!c) return null
  const type = c.type as any
  return {
    column: c.name, type, op: type === 'bool' ? 'is_false' : type === 'date' ? 'older_than' : type === 'text' ? 'ne' : 'lt',
    value: type === 'date' ? 1 : null, unit: type === 'date' ? 'days' : null,
  }
}
