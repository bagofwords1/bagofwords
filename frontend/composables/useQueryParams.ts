/**
 * Query parameter helpers shared by every editor that declares ParamSpecs
 * next to code: the report's query editor (QueryCodeEditorModal) and the
 * catalog's saved-query form (EntityEditModal). Pure functions over the
 * ParamSpec shape in backend/app/schemas/param_schema.py — no state.
 */

export type ParamSpecDraft = {
  name: string
  type?: string
  label?: string | null
  source?: 'input' | 'identity' | 'input_identity_default' | string
  default?: any
  required?: boolean
  identity_binding?: string | null
  options?: any[] | null
  options_source?: { query_id: string; value_column: string; label_column?: string | null } | null
  [key: string]: any
}

export const PARAM_TYPES = ['string', 'number', 'date', 'date_range', 'id', 'list'] as const

export function newParamSpec(): ParamSpecDraft {
  return {
    name: '', type: 'string', label: '', source: 'input',
    default: null, required: false, identity_binding: 'viewer.email',
    options: null, options_source: null,
  }
}

/** Input params (the ones a test value applies to); identity ones are bound server-side. */
export function editableParamSpecs(specs: ParamSpecDraft[]): ParamSpecDraft[] {
  return (specs || []).filter(s => s && s.source !== 'identity' && s.name)
}

/**
 * Does the code treat NULL for this param as "All"? Heuristics for the SQL
 * optional pattern and the python guard — drives honest placeholders and the
 * 0-rows hint (a strict `= :name` with NULL matches nothing).
 */
export function usesOptionalPattern(code: string, name: string): boolean {
  if (!name) return false
  const src = code || ''
  try {
    return new RegExp(':' + name + '\\s+is\\s+null', 'i').test(src)
      || new RegExp("params\\.get\\((['\"])" + name + "\\1\\)").test(src)
      || new RegExp('\\b' + name + '\\b\\s+is\\s+None').test(src)
  } catch { return false }
}

export function testValuePlaceholder(code: string, spec: ParamSpecDraft): string {
  if (spec.type === 'date_range') {
    const d = dateRangeToSend(spec.default)
    if (d) return `default ${d.from ? dateInputValue(d.from) || d.from : '…'} – ${d.to ? dateInputValue(d.to) || d.to : '…'}`
  } else if (spec.default != null && spec.default !== '' && valueFitsParamType('string', spec.default)) {
    return String(spec.default)
  }
  return usesOptionalPattern(code, spec.name) ? '(All)' : 'empty = no rows'
}

export function parseParamOptions(raw: string): string[] | null {
  const items = raw.split(',').map(s => s.trim()).filter(Boolean)
  return items.length ? items : null
}

/** The declarations as the backend stores them: named rows, normalized fields. */
export function cleanParamSpecs(specs: ParamSpecDraft[]): any[] {
  return (specs || [])
    .filter(s => s && s.name)
    .map(s => ({
      name: s.name,
      type: s.type || 'string',
      label: s.label || null,
      source: s.source || 'input',
      default: s.default === '' ? null : s.default,
      required: !!s.required,
      identity_binding: (s.source === 'identity' || s.source === 'input_identity_default')
        ? (s.identity_binding || 'viewer.email') : null,
      options: Array.isArray(s.options) && s.options.length ? s.options : null,
      options_source: (s.options_source && s.options_source.query_id && s.options_source.value_column)
        ? {
            query_id: s.options_source.query_id,
            value_column: s.options_source.value_column,
            label_column: s.options_source.label_column || null,
          }
        : null,
    }))
}

/** Test values for the input params that have one (empty = let the backend resolve the default). */
export function collectTestValues(specs: ParamSpecDraft[], values: Record<string, any>): Record<string, any> {
  const out: Record<string, any> = {}
  for (const spec of editableParamSpecs(specs)) {
    let v = (values || {})[spec.name]
    // date_range: only the bounds that are set; none set = the default
    if (spec.type === 'date_range') v = dateRangeToSend(v) ?? undefined
    if (v !== undefined && v !== '') out[spec.name] = v
  }
  return out
}

/**
 * A strict-equality param that resolved to NULL explains a 0-row result
 * better than the empty table does. Null when there is nothing to say.
 */
export function zeroRowsHint(
  rows: any[] | null | undefined,
  applied: Record<string, any> | null | undefined,
  specs: ParamSpecDraft[],
  code: string,
): string | null {
  if (!Array.isArray(rows) || rows.length !== 0) return null
  const values = applied || {}
  const culprit = editableParamSpecs(specs).find(s =>
    (values[s.name] === null || values[s.name] === undefined)
    && Object.prototype.hasOwnProperty.call(values, s.name)
    && !usesOptionalPattern(code, s.name))
  if (!culprit) return null
  return `'${culprit.name}' was empty and resolved to NULL — a strict '= :${culprit.name}' filter matches nothing. ` +
    `Set a test value, or use the '(:${culprit.name} IS NULL OR col = :${culprit.name})' pattern for an All behavior.`
}

// ── date_range values in viewer controls ─────────────────────────────────────
// A date_range value travels as {from, to} (either bound optional). A plain
// text input bound to it renders "[object Object]", so the param bars show
// two date inputs and go through these helpers instead.

/** <input type="date"> only accepts YYYY-MM-DD: the date part of a bound, or ''. */
export function dateInputValue(v: any): string {
  const m = typeof v === 'string' ? v.match(/^\d{4}-\d{2}-\d{2}/) : null
  return m ? m[0] : ''
}

/**
 * A copy of `range` with one bound set (or removed when `value` is empty).
 * The date input only yields plain dates, so the other bound is cut to its
 * date part too: a date next to a timestamp is a mixed range the backend
 * refuses, and the input only ever showed that bound's date anyway.
 */
export function withDateRangeBound(range: any, key: 'from' | 'to', value: string): Record<string, any> {
  const next: Record<string, any> = range && typeof range === 'object' && !Array.isArray(range) ? { ...range } : {}
  if (value) next[key] = value
  else delete next[key]
  const other = key === 'from' ? 'to' : 'from'
  if (next[other] != null && next[other] !== '') {
    const d = dateInputValue(next[other])
    if (d) next[other] = d
  }
  return next
}

/** Both bounds set and 'from' after 'to' (compared as calendar dates). */
export function dateRangeReversed(range: any): boolean {
  if (!range || typeof range !== 'object') return false
  const f = dateInputValue(range.from), t = dateInputValue(range.to)
  return !!(f && t && f > t)
}

/** Does `v` fit a param of type `type`? (date_range takes an object, others a scalar/list.) */
export function valueFitsParamType(type: string | undefined, v: any): boolean {
  if (v === null || v === undefined || v === '') return true
  const isRange = typeof v === 'object' && !Array.isArray(v)
  return type === 'date_range' ? isRange : !isRange
}

/**
 * What a viewer run sends for a date_range control: the set bounds; null
 * (= All) when the viewer cleared it but the param has a default, since an
 * omitted param would bring the default back; undefined (= omit) otherwise.
 * A required param can't be All, so a cleared one is omitted (default).
 */
export function dateRangeRunValue(spec: ParamSpecDraft, v: any): Record<string, any> | null | undefined {
  const sent = dateRangeToSend(v)
  if (sent) return sent
  return (dateRangeToSend(spec.default) && !spec.required) ? null : undefined
}

/** The bounds worth sending; null when neither is set (= the param's default/All). */
export function dateRangeToSend(range: any): Record<string, any> | null {
  if (!range || typeof range !== 'object' || Array.isArray(range)) return null
  const out: Record<string, any> = {}
  for (const k of ['from', 'to'] as const) {
    if (range[k] != null && range[k] !== '') out[k] = range[k]
  }
  return Object.keys(out).length ? out : null
}
