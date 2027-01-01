/** What the server says it left out of a run it started (`skipped_cases`). */
export function useEvalRunStart() {
  const { t } = useI18n()
  const toast = useToast()
  const { getErrorMessage } = useErrorMessage()

  /** Say which tests were not run, and why, when a run left some out. */
  function toastSkipped(run: any) {
    const count = Number(run?.skipped_count || 0)
    if (!count) return
    const named = (run.skipped_cases || []).slice(0, 3).map((c: any) => `${c.name}: ${getErrorMessage({ data: { ...c, detail: c.reason } })}`).join('\n')
    toast.add({
      title: t('evals.run.skipped', { n: count }, count),
      description: named || t('evals.run.skippedNotYours'),
      color: 'amber',
      timeout: 10000,
    })
  }

  /** What started a run, in words: "manually", "from a chat". */
  function triggerLabel(reason?: string | null) {
    const r = String(reason || 'manual').toLowerCase()
    if (r === 'manual') return t('evals.run.triggerManually')
    if (r === 'agent_run_eval') return t('evals.run.triggerChat')
    if (r === 'resolved_eval') return t('evals.run.triggerSuggestion')
    if (r.startsWith('automation:')) return t('evals.run.triggerSelfLearning')
    return r
  }

  return { toastSkipped, triggerLabel }
}
