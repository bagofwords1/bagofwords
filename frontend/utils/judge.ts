// What the judge can say about an answer, shared by Diagnosis, the trace and
// settings. Labels live in the catalogs under `judge.*`; the keys mirror
// backend/app/ai/agents/judge/checks.py.

export const JUDGE_ISSUES = [
  'not_completed', 'not_grounded', 'ignored_instruction', 'wrong_data', 'bad_question',
  'missing_context', 'user_corrected', 'custom',
] as const

// The built-in checks, in the order they are shown.
export const JUDGE_CHECKS = [
  'completed', 'grounded', 'followed_instructions', 'right_data', 'asked_well', 'missing_context', 'reaction',
] as const

export type JudgeStatus = 'passed' | 'flagged' | 'confirmed' | 'unconfirmed' | 'not_scored'

export interface JudgeCheck {
  key: string
  source: 'builtin' | 'organization' | 'harness'
  issue: string | null
  verdict: 'confirmed' | 'rejected' | 'unsure' | null
  found_by: 'first' | 'second' | null
  // Absent on a private run, and for your own questions without permission.
  answer?: string | null
  probability?: number | null
  question?: string | null
  why?: string | null
  quote?: string | null
  cause?: string | null
  suggested_fix?: string | null
  tool_execution_id?: string | null
}

export interface Judgement {
  status: JudgeStatus
  reason: string | null
  version: number
  answered: string | null
  quality: number | null
  reaction: string | null
  signals: string[]
  sampled: boolean
  double_checked: boolean
  checks: JudgeCheck[]
  withheld: boolean
  first_model: string | null
  second_model: string | null
}

type T = (key: string, params?: Record<string, any>) => string
type TE = (key: string) => boolean

/** A label from the catalog, or the raw key for one this build does not know. */
const label = (ns: string, key: string, t: T, te: TE) => (te(`judge.${ns}.${key}`) ? t(`judge.${ns}.${key}`) : key)

export const issueLabel = (issue: string, t: T, te: TE) => label('issues', issue, t, te)
export const causeLabel = (cause: string, t: T, te: TE) => label('causes', cause, t, te)
export const checkLabel = (key: string, t: T, te: TE) =>
  (key.startsWith('custom:') ? t('judge.checks.custom') : label('checks', key, t, te))

/** A problem that stands, as filters and counts see it: no second look yet, or confirmed by it. */
export const isLive = (c: JudgeCheck) => !!c.issue && (!c.verdict || c.verdict === 'confirmed')
export const liveProblems = (j: Judgement) => j.checks.filter(isLive)
/** Problems the second look rejected or could not settle. */
export const unconfirmedProblems = (j: Judgement) => j.checks.filter(c => c.issue && !isLive(c))
export const passedChecks = (j: Judgement) => j.checks.filter(c => !c.issue)

export const PILL = 'inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium whitespace-nowrap'
export const PILL_TONE = {
  good: 'bg-green-100 dark:bg-green-900/50 text-green-800 dark:text-green-300',
  bad: 'bg-red-100 dark:bg-red-900/50 text-red-800 dark:text-red-300',
  warn: 'bg-amber-100 dark:bg-amber-900/40 text-amber-800 dark:text-amber-300',
  neutral: 'bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300',
} as const
