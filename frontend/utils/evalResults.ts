/** A case's outcome. One that ended without any rule judged has the status
    'pass', but nothing was verified: 'no_checks'. Takes a result of the run API
    (`result_json`) or a row of a chat tool's output (`unchecked`; older
    conversations have neither, and keep what they said). */
export function evalOutcome(r: any): string {
  const totals = r?.result_json?.totals
  const unchecked = r?.unchecked ?? ('result_json' in (r || {}) && !(totals?.passed || totals?.failed))
  return r?.status === 'pass' && unchecked ? 'no_checks' : r?.status || ''
}

export function countEvalResults(results: any[]) {
  const outcomes = results.map(evalOutcome)
  const count = (outcome: string) => outcomes.filter(o => o === outcome).length
  const counts = {
    passed: count('pass'), failed: count('fail'), errors: count('error'), stopped: count('stopped'),
    unchecked: count('no_checks'),
  }
  return {
    ...counts,
    total: results.length,
    inProgress: count('in_progress'),
    finished: Object.values(counts).reduce((a, b) => a + b, 0),
  }
}

/** A build's eval badge: 'passed' only when every case got to its end and at
    least one was verified, so never for a stopped run. */
export function buildTestStatus(c: ReturnType<typeof countEvalResults>): 'pending' | 'passed' | 'failed' | undefined {
  if (c.inProgress) return 'pending'
  if (c.failed + c.errors) return 'failed'
  return c.passed && !c.stopped ? 'passed' : undefined
}

/** The strip a finished background run leaves in its chat: how it ended, and its text. */
export function evalRunEventOutcome(meta: any): 'success' | 'no_checks' | 'error' {
  if (meta?.total > 0 && meta.unchecked === meta.total) return 'no_checks'
  return meta?.status === 'success' ? 'success' : 'error'
}

export function evalRunFinishedLabel(meta: any, t: (key: string, params?: any) => string): string {
  const nothingChecked = evalRunEventOutcome(meta) === 'no_checks'
  return [
    t('events.evalRunFinished', {
      title: meta.title || '', passed: meta.passed ?? 0, total: meta.total ?? 0,
      status: nothingChecked ? t('evals.run.noChecks') : meta.status || '',
    }),
    meta.unchecked && !nothingChecked ? t('evals.run.noChecksCount', { n: meta.unchecked }) : '',
    meta.errors ? t('tools.runEval.error', { count: meta.errors }) : '',
  ].filter(Boolean).join(' · ')
}
