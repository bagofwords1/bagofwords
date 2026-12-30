// Scheduled tasks and watches someone shared with me that I have not answered
// yet.
//
// The share notification is the "not answered" marker: a task is pending
// while its share notification is unread and I have not turned it on. Turn on
// and Not now both mark it read, so the top bar, the home page row and the
// bell stay in step without any storage of their own. One shared state, so
// every place that shows it agrees.

export type SharedTaskInvite = { kind: 'task' | 'watch'; task: any; notificationIds: string[]; done: boolean }

export const useSharedTaskInvites = () => {
  const invites = useState<SharedTaskInvite[]>('sharedTaskInvites', () => [])
  const busyId = useState<string | null>('sharedTaskInvitesBusy', () => null)
  // Bumped when a task is turned on from here, so open lists can refresh.
  const turnedOnVersion = useState<number>('sharedTaskInvitesTurnedOn', () => 0)
  const { fetchCount } = useNotifications()
  const toast = useToast()
  const { invites: watchInvites, load: loadWatches } = useWatches()
  const { t } = useI18n()

  async function load() {
    try {
      const [notes, shared] = await Promise.all([
        useMyFetch('/notifications', { query: { source: 'share', unread: true } }),
        useMyFetch('/shared-scheduled-tasks', { query: { view: 'shared_with_me' } }),
      ])
      const items = (((notes.data.value as any)?.items) || [])
        .filter((n: any) => n.type === 'share_scheduled_task' && n.subject?.task_id)
      const tasks = new Map<string, any>((((shared.data.value as any)?.tasks) || [])
        .map((task: any) => [String(task.id), task]))
      const byTask = new Map<string, SharedTaskInvite>()
      for (const n of items) {
        const task = tasks.get(String(n.subject.task_id))
        if (!task || task.enrollment?.is_active) continue
        const inv = byTask.get(task.id) || { kind: 'task' as const, task, notificationIds: [], done: false }
        inv.notificationIds.push(n.id)
        byTask.set(task.id, inv)
      }
      const shares = (((notes.data.value as any)?.items) || []).filter((n: any) => n.type === 'share_watch' && n.subject?.shared_watch_id)
      if (shares.length) await loadWatches().catch(() => {})
      for (const n of shares) {
        const w = watchInvites.value.find((x) => x.id === String(n.subject.shared_watch_id))
        if (!w?.has_access) continue
        const inv = byTask.get(w.id) || { kind: 'watch' as const, task: { ...w, shared_by: w.owner_name }, notificationIds: [], done: false }
        inv.notificationIds.push(n.id)
        byTask.set(w.id, inv)
      }
      // Keep a just-answered row on screen for its confirmation.
      const done = invites.value.filter((inv) => inv.done)
      invites.value = [...done, ...[...byTask.values()].filter((inv) => !done.some((d) => d.task.id === inv.task.id))]
    } catch {
      invites.value = invites.value.filter((inv) => inv.done)
    }
  }

  async function markAnswered(inv: SharedTaskInvite) {
    await Promise.all(inv.notificationIds.map((id) =>
      useMyFetch(`/api/notifications/${id}/read`, { method: 'POST', body: { read: true } }).catch(() => null)))
    fetchCount()
  }

  const drop = (inv: SharedTaskInvite) => { invites.value = invites.value.filter((x) => x.task.id !== inv.task.id) }

  async function turnOn(inv: SharedTaskInvite) {
    busyId.value = inv.task.id
    try {
      const res = await (inv.kind === 'watch'
        ? useMyFetch(`/watches/shared/${inv.task.id}/turn-on`, { method: 'POST', body: {} })
        : useMyFetch(`/shared-scheduled-tasks/${inv.task.id}/enrollment`, { method: 'PUT', body: { is_active: true } }))
      const err = (res as any).error?.value
      if (err) {
        const status = err?.statusCode ?? err?.status
        if (status === 404 || status === 403) {
          // Not shared with me any more: nothing to turn on.
          await markAnswered(inv)
          drop(inv)
        } else {
          // Anything else may pass: keep the invite so I can try again.
          toast.add({ title: t('common.error'), description: t('scheduled.updateFailed'), color: 'red' })
        }
        return
      }
      await markAnswered(inv)
      if (inv.kind === 'watch') loadWatches().catch(() => {})
      turnedOnVersion.value++
      inv.done = true
      invites.value = [...invites.value]
      setTimeout(() => drop(inv), 4000)
    } catch {
      toast.add({ title: t('common.error'), description: t('scheduled.updateFailed'), color: 'red' })
    } finally {
      busyId.value = null
    }
  }

  async function notNow(inv: SharedTaskInvite) {
    drop(inv)
    await markAnswered(inv)
  }

  return { invites, busyId, turnedOnVersion, load, turnOn, notNow }
}
