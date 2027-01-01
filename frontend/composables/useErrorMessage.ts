/**
 * Resolve a localized error message from a fetch error.
 *
 * The backend's `AppError` handler returns JSON of the shape:
 *   { detail, error_code, params, status_code }
 *
 * When `error_code` is present and the current i18n catalog has a matching
 * `errors.<error_code>` key, we return the localized message (with params
 * interpolated). Otherwise we fall back to the server-provided `detail` /
 * `message`, and finally to a generic localized string.
 *
 * Usage:
 *   const { getErrorMessage } = useErrorMessage()
 *   try { await doThing() } catch (e) {
 *     toast.add({ description: getErrorMessage(e, t('errors.generic')) })
 *   }
 */
/**
 * The catalog keys an error code may live under, in lookup order. Most codes
 * hold a dot ("artifact.not_found") and the catalog stores them as flat keys
 * under `errors`, but vue-i18n reads a dotted path as nesting
 * (errors → artifact → not_found), so the flat key needs bracket form.
 */
export function errorCatalogKeys(code: string): string[] {
  return [`errors.${code}`, `errors['${code}']`]
}

/**
 * The localized message for an AppError payload, or null when the catalog
 * has no entry for its code. The catalog wins over the server's `detail`
 * whenever it has one: `detail` is the server's English (backend/AGENTS.md:
 * "the frontend localizes via the error_code").
 */
export function catalogMessage(
  payload: { error_code?: string; params?: Record<string, unknown> },
  t: (key: string, params: Record<string, unknown>) => string,
  te: (key: string) => boolean,
): string | null {
  const code = payload.error_code
  if (!code) return null
  // A code that covers several refusals says which one in `reason`, and may
  // have a line of its own for it ("test_case.invalid.regex").
  const reason = payload.params?.reason
  const codes = typeof reason === 'string' && /^\w+$/.test(reason) ? [`${code}.${reason}`, code] : [code]
  const key = codes.flatMap(errorCatalogKeys).find((k) => te(k))
  if (!key) return null
  // A list parameter (the query errors of a swallowed failure) reads as
  // text, not as the JSON vue-i18n would print for it.
  const params = Object.fromEntries(Object.entries(payload.params ?? {}).map(
    ([name, value]) => [name, Array.isArray(value) ? value.join('; ') : value],
  ))
  return t(key, params)
}

/**
 * Error codes whose `detail` is a specific, field-level reason that must reach
 * the user verbatim rather than be replaced by the generic localized line.
 * Resource writes return these from the artifact-resource SDK; the detail names
 * the field and what was wrong (too long, required, must be unique, …).
 */
export const DETAIL_FIRST_CODES = new Set<string>([
  'ARTIFACT_RESOURCE_VALIDATION',
  'ARTIFACT_RESOURCE_CONFLICT',
])

/**
 * The server's specific `detail` for a code whose detail must reach the user
 * verbatim, or null to fall back to the localized catalog line. Pure, so the
 * precedence is unit-tested without an i18n context.
 */
export function specificDetail(payload: { error_code?: string; detail?: unknown }): string | null {
  if (
    payload.error_code &&
    DETAIL_FIRST_CODES.has(payload.error_code) &&
    typeof payload.detail === 'string' &&
    payload.detail
  ) {
    return payload.detail
  }
  return null
}

/**
 * The readable text of a server `detail`, or null when it has none. Most
 * routes send a string; a few send an object whose `message` is the reason
 * (a usage quota adds its numbers beside it), which must not be shown as
 * JSON. Pure, so it is unit-tested without an i18n context.
 */
export function detailText(detail: unknown): string | null {
  if (typeof detail === 'string') return detail || null
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const message = (detail as { message?: unknown }).message
    if (typeof message === 'string' && message) return message
  }
  return null
}

/**
 * The readable text of a FastAPI validation `detail` (a list of `{loc, msg}`),
 * or null when it is not one. Names the field and the reason only, never the
 * echoed input value. Pure, so it is unit-tested without an i18n context.
 */
export function validationText(detail: unknown): string | null {
  if (!Array.isArray(detail)) return null
  const messages = detail.slice(0, 5)
    .filter(item => item && typeof item.msg === 'string' && item.msg)
    .map((item) => {
      const field = (Array.isArray(item.loc) ? item.loc : []).filter((part: unknown) => part !== 'body').join('.')
      const reason = item.msg.replace(/^Value error,\s*/, '')
      return field ? `${field}: ${reason}` : reason
    })
  return messages.length ? messages.join('; ') : null
}

export function useErrorMessage() {
  const { t, te } = useI18n()

  function extractPayload(err: unknown): {
    error_code?: string
    detail?: string | Array<{ loc?: unknown[]; msg?: string }>
    message?: string
    params?: Record<string, unknown>
  } {
    if (!err || typeof err !== 'object') return {}
    const anyErr = err as any
    // Nuxt/Ofetch error wraps the body on .data; direct responses may have .response._data
    const data =
      anyErr?.data ??
      anyErr?.response?._data ??
      anyErr?.value?.data ??
      {}
    if (typeof data !== 'object' || data === null) return {}
    return data as any
  }

  function getErrorMessage(err: unknown, fallback?: string): string {
    const payload = extractPayload(err)
    // A few codes carry a specific, field-level reason in `detail` (which field
    // failed validation, or which unique value already exists). For those the
    // generic localized catalog line ("Invalid resource request") would hide the
    // only useful part, so the server's detail wins. Every other code localizes.
    const specific = specificDetail(payload)
    if (specific) return specific
    const localized = catalogMessage(payload, t, te)
    if (localized) return localized
    // Fall back to server-provided English string, then caller fallback, then generic.
    // FastAPI validation responses are arrays, not localized AppError envelopes.
    const serverText = detailText(payload.detail) ?? validationText(payload.detail)
    if (serverText) return serverText
    if (typeof payload.message === 'string' && payload.message) return payload.message
    if (fallback) return fallback
    return t('errors.generic')
  }

  function getErrorCode(err: unknown): string | undefined {
    return extractPayload(err).error_code
  }

  return { getErrorMessage, getErrorCode }
}
