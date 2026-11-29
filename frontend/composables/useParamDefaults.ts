// A saved query's Run sends only parameter values that differ from the
// declared defaults: all defaults is a plain Run (which may refresh the shared
// result), anything else is the caller's own run. "Differs" must mean what it
// means to the server, or a filter is silently dropped (or a default run turns
// personal) - so equality follows query_params._coerce_scalar.

// undefined = an empty text input, i.e. "use the default"; null = "All"
// picked explicitly (a select's null option), which the server honours over
// a non-null default.
export function normalizeParamValue(spec: any, v: any): any {
  if (v === undefined || v === '') return undefined
  if (spec.type === 'list' && typeof v === 'string') {
    const items = v.split(',').map((x: string) => x.trim()).filter(Boolean)
    return items.length ? items : undefined
  }
  return v
}

// Same equality the server applies when it coerces the value
// (query_params._coerce_scalar): string/id verbatim, number numerically,
// date with surrounding spaces ignored.
export function isDefaultValue(spec: any, v: any): boolean {
  if (v === undefined) return true
  // input_identity_default: the server never uses spec.default - an absent or
  // null value resolves to the runner's identity binding. So only "nothing
  // given" is the default; any typed value is a filter and is sent.
  if (spec.source === 'input_identity_default') return v === null
  const d = spec.default ?? null
  if (v === null || d === null) return v === d
  switch (spec.type) {
    case 'number': {
      const s = String(v).trim()
      return s !== '' && Number(s) === Number(d)
    }
    case 'date':
      return String(v).trim() === String(d).trim()
    case 'string':
    case 'id':
      return String(v) === String(d)
    default:
      return JSON.stringify(v) === JSON.stringify(normalizeParamValue(spec, d) ?? null)
  }
}

// The `params` body of a Run: only values that differ from the defaults
// (list-typed params submit arrays; the input takes comma-separated text).
// An explicit "All" over a non-null default is sent as null. Empty = a plain
// Run with every default.
export function buildRunParams(specs: any[], values: Record<string, any>): Record<string, any> {
  const params: Record<string, any> = {}
  for (const s of specs) {
    const v = normalizeParamValue(s, values[s.name])
    if (isDefaultValue(s, v)) continue
    params[s.name] = v
  }
  return params
}
