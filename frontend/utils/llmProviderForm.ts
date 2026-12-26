// The rules of the provider form: which fields a provider has, what must be
// filled in, and what is sent to the server. Shared by the settings dialog and
// onboarding (composables/useLlmProviderForm.ts), so a provider can be set up
// the same way in both.
import {
    decisionModelConfig,
    isLiteLLM,
    isOpenAICompatible,
    type DecisionFormat,
    type LlmModelKind,
} from './llmProviderTypes'

export type Credentials = Record<string, any>

export type ModelRow = {
    // Stable list key; a draft has no id and may have no model id yet.
    key: string
    // Set on a model that is already saved.
    id?: string
    model_id: string
    name: string
    // Typed in by hand and not saved yet.
    draft: boolean
    is_custom: boolean
    is_preset: boolean
    is_enabled: boolean
    is_default?: boolean
    kind: LlmModelKind
    image: boolean
    decisionFormat: DecisionFormat
    config?: Record<string, any> | null
    supports_vision: boolean
    supports_vision_override: boolean | null
    context_window_tokens: number | null
    context_window_tokens_override: number | null
}

export type HeaderRow = { key: string; value: string }
export type ForwardRow = { header: string; kind: string; extra: string }

export const AUTH_MODES: Record<string, readonly string[]> = {
    azure: ['api_key', 'entra_client_secret', 'entra_default'],
    bedrock: ['iam', 'access_keys', 'api_key'],
    vertex: ['adc', 'service_account'],
}

export function authMode(type: string, credentials: Credentials): string {
    return credentials.auth_mode || AUTH_MODES[type]?.[0] || 'api_key'
}

/** The fields a provider cannot do without, as the form stands. */
export function requiredFields(type: string, credentials: Credentials): string[] {
    const mode = authMode(type, credentials)
    if (type === 'azure') {
        return ['endpoint_url', ...(mode === 'api_key' ? ['api_key']
            : mode === 'entra_client_secret' ? ['tenant_id', 'client_id', 'client_secret'] : [])]
    }
    if (type === 'bedrock') {
        return ['region', ...(mode === 'api_key' ? ['api_key']
            : mode === 'access_keys' ? ['aws_access_key_id', 'aws_secret_access_key'] : [])]
    }
    // A service-account key names its own project.
    if (type === 'vertex') return mode === 'service_account' ? ['service_account_json'] : ['project_id']
    // A local server may need no key.
    if (isOpenAICompatible(type)) return ['base_url']
    return ['api_key']
}

export const SECRET_FIELDS = [
    'api_key', 'client_secret', 'aws_access_key_id', 'aws_secret_access_key', 'aws_session_token', 'service_account_json',
]

const filled = (value: unknown) => typeof value === 'string' ? value.trim() !== '' : value != null

export function missingFields(type: string, credentials: Credentials, saved: boolean): string[] {
    return requiredFields(type, credentials)
        // Left blank on a saved provider, a secret keeps its stored value.
        .filter(field => !filled(credentials[field]) && !(saved && SECRET_FIELDS.includes(field)))
}

export function newCredentials(type: string): Credentials {
    const credentials: Credentials = {}
    if (AUTH_MODES[type]) credentials.auth_mode = AUTH_MODES[type]![0]
    if (isOpenAICompatible(type)) credentials.verify_ssl = true
    if (type === 'vertex') credentials.location = 'global'
    return credentials
}

/** The form's fields for a saved provider. Settings come back as saved;
 * secrets never do, and blank keeps what is stored. */
export function savedCredentials(type: string, config: Record<string, any> | null | undefined): Credentials {
    const cfg = config || {}
    const credentials: Credentials = { api_key: null }
    const settings: Record<string, any> = {}
    if (AUTH_MODES[type]) settings.auth_mode = AUTH_MODES[type]![0]
    if (type === 'openai') Object.assign(settings, { base_url: null, enable_web_search: false })
    if (type === 'azure') {
        Object.assign(settings, {
            endpoint_url: null, tenant_id: null, client_id: null, use_responses_api: false, enable_web_search: false,
        })
    }
    if (isOpenAICompatible(type)) Object.assign(settings, { base_url: null, verify_ssl: true, use_responses_api: false })
    if (type === 'bedrock') Object.assign(settings, { region: null, role_arn: '', external_id: '', role_session_name: '' })
    if (type === 'vertex') Object.assign(settings, { project_id: null, location: 'global' })
    for (const [field, fallback] of Object.entries(settings)) credentials[field] = cfg[field] ?? fallback
    return credentials
}

const FORWARD_ATTR = 'membership.attr'
const FORWARD_STATIC = 'static'
export const FORWARD_KINDS = [
    'user.email', 'user.name', 'user.id', 'membership.role', FORWARD_ATTR, 'agent.name', FORWARD_STATIC,
] as const
export const forwardNeedsExtra = (kind: string) => kind === FORWARD_ATTR || kind === FORWARD_STATIC

export function savedHeaderRows(config: Record<string, any> | null | undefined): { headers: HeaderRow[]; forwards: ForwardRow[] } {
    const headers = Object.entries(config?.headers || {}).map(([key, value]) => ({ key, value: String(value ?? '') }))
    const forwards = ((config?.header_injection || []) as any[]).map((rule) => {
        const source = String(rule?.source || '')
        const prefix = [FORWARD_ATTR, FORWARD_STATIC].find(kind => source.startsWith(`${kind}:`))
        return prefix
            ? { header: rule.header, kind: prefix, extra: source.slice(prefix.length + 1) }
            : { header: rule.header, kind: source, extra: '' }
    })
    return { headers, forwards }
}

/** The credentials as sent: header rows folded in, and what the chosen
 * sign-in hides left out, so a value typed before switching is not saved. */
export function sentCredentials(type: string, credentials: Credentials, headerRows: HeaderRow[], forwardRows: ForwardRow[]): Credentials {
    const sent: Credentials = { ...credentials }
    sent.headers = Object.fromEntries(headerRows
        .map(row => [row.key.trim(), row.value.trim()])
        .filter(([key, value]) => key && value))
    sent.header_injection = forwardRows
        .filter(row => row.header.trim() && (row.kind !== FORWARD_ATTR || row.extra.trim()))
        .map(row => ({
            header: row.header.trim(),
            source: row.kind === FORWARD_ATTR ? `${FORWARD_ATTR}:${row.extra.trim()}`
                : row.kind === FORWARD_STATIC ? `${FORWARD_STATIC}:${row.extra}` : row.kind,
        }))
    const mode = authMode(type, credentials)
    if (type === 'bedrock') {
        if (mode === 'api_key') sent.role_arn = ''
        // The external id and session name belong to the role.
        if (!sent.role_arn) Object.assign(sent, { external_id: '', role_session_name: '' })
    }
    return sent
}

/** The rows a save or a connection test covers: every saved model, and the
 * ticked ones of the rest. A test also says what each saved model is; a save
 * leaves that alone. */
export function sentModels(rows: ModelRow[], purpose: 'save' | 'test' = 'save') {
    return rows
        .filter(row => row.id || (row.is_enabled && row.model_id.trim()))
        .map((row) => {
            const model_id = row.model_id.trim()
            const sent: Record<string, any> = {
                model_id,
                name: row.name.trim() || model_id,
                is_custom: row.is_custom,
                is_preset: row.is_preset,
                is_enabled: row.is_enabled,
                supports_vision: row.supports_vision,
                // What an admin set by hand is kept when the catalog changes.
                supports_vision_override: row.draft ? row.supports_vision : row.supports_vision_override,
                context_window_tokens_override: row.draft ? row.context_window_tokens : row.context_window_tokens_override,
            }
            // A catalog model not saved yet takes its facts from the catalog.
            if (row.id || row.draft) sent.context_window_tokens = row.context_window_tokens
            if (row.draft) sent.model_kind = row.kind
            if (row.draft && row.kind === 'decision') sent.config = decisionModelConfig(row.decisionFormat)
            if (row.id) {
                sent.id = row.id
                if (purpose === 'test') {
                    Object.assign(sent, { is_default: !!row.is_default, model_kind: row.kind })
                    if (row.kind === 'decision') sent.config = row.config || null
                }
            }
            return sent
        })
}

/** Model ids that appear on more than one row: only one can be saved. */
export function duplicateModelIds(rows: ModelRow[]): string[] {
    const ids = rows.map(row => row.model_id.trim()).filter(Boolean)
    return [...new Set(ids.filter((id, index) => ids.indexOf(id) !== index))]
}

/** A free name for a new provider: "OpenAI", then "OpenAI 2", … */
export function freeProviderName(base: string, taken: string[]): string {
    const used = new Set(taken.map(name => name.trim().toLowerCase()))
    let name = base
    for (let n = 2; used.has(name.toLowerCase()); n += 1) name = `${base} ${n}`
    return name
}

/** "Custom (OpenAI Compatible)" → "Custom". */
export const providerDisplayName = (name: string) => name.replace(/\s*\(OpenAI Compatible\)/gi, '').trim()

/** Whether one of the models can hold a conversation; decision, speech and
 * image models can't. */
export const hasChatModel = (type: string, rows: ModelRow[], proxyModels: string[]) =>
    hasModelsToSave(type, rows.filter(row => row.kind === 'chat' && !row.image), proxyModels)

export function hasModelsToSave(type: string, rows: ModelRow[], proxyModels: string[]): boolean {
    return rows.some(row => row.is_enabled && row.model_id.trim()) || (isLiteLLM(type) && proxyModels.length > 0)
}
