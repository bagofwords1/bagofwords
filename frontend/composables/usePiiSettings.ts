import { reactive, ref, computed } from 'vue'

// PII protection settings, shared by the policies list (/settings/pii) and the
// policy editor (/settings/pii/<policy>): one copy of the config, one save queue.

export const PII_DEFAULT = 'default'
export const PII_EXEMPT = 'exempt'
// Agent assignment: "no agent policy" (only the provider's policy applies).
// The colon keeps both apart from policy ids (a policy may be named "none").
export const PII_NONE = ':none'
// Agent assignment: use the org's default agent policy (stored as no entry).
export const PII_INHERIT = ':inherit'
export const PII_DEFAULT_MIN_SCORE = 0.7

export type PiiRuleKind = 'builtin' | 'custom' | 'detector'
export interface PiiRuleOptions { enabled?: boolean; action?: string; replacement?: string; min_score?: number }
export interface PiiPolicy {
    name: string
    mode: string
    redact_context: boolean
    builtin_overrides: Record<string, PiiRuleOptions>
    custom_overrides: Record<string, PiiRuleOptions>
    detector_overrides: Record<string, PiiRuleOptions>
    on_detector_error: string
}
// terms: exact words/phrases; checksum: luhn | iban | il_id | aba; context: words one of which must be near a match.
export interface PiiCustomRule { id: string; name: string; patterns: string[]; replacement: string; terms?: string[]; checksum?: string | null; context?: string[] }
export const PII_CHECKSUMS = ['luhn', 'iban', 'il_id', 'aba'] as const

const emptyPolicy = (name: string): PiiPolicy => ({
    name, mode: 'replace', redact_context: false, builtin_overrides: {}, custom_overrides: {},
    detector_overrides: {}, on_detector_error: 'block',
})

const pii = reactive<{
    enabled: boolean
    custom_rules: PiiCustomRule[]
    policies: Record<string, PiiPolicy>
    provider_policies: Record<string, string>
    agent_policies: Record<string, string>
    default_agent_policy: string
}>({
    enabled: false,
    custom_rules: [],
    policies: { [PII_DEFAULT]: emptyPolicy('Default') },
    provider_policies: {},
    agent_policies: {},
    default_agent_policy: PII_NONE,
})
const loading = ref(true)
const loaded = ref(false)
const providers = ref<Array<{ id: string; name: string; provider_type: string }>>([])
const providersLoaded = ref(false)
// Reading the providers needs its own permission: without the list, nothing
// may be said about which provider uses which policy.
const providersState = ref<'ok' | 'forbidden' | 'error'>('ok')
const agents = ref<Array<{ id: string; name: string; type: string }>>([])
const agentsLoaded = ref(false)
const builtinRules = ref<Array<{ id: string; name: string; replacement: string; pattern_count: number; enabled_by_default?: boolean }>>([])
// The detector (Presidio) on this instance, if any: names, locations, organizations.
const detector = ref<{ available: boolean; name: string | null; entities: Array<{ id: string; name: string; replacement: string; kind?: 'ner' | 'pattern' | 'context'; min_score?: number }> }>(
    { available: false, name: null, entities: [] }
)

let running: Promise<boolean> | null = null
let queued: Promise<boolean> | null = null
// Counts saves, so a load knows whether what it read is still current.
let saveCount = 0

export function usePiiSettings() {
    const { t } = useI18n()
    const toast = useToast()

    const policyLabel = (id: string) =>
        id === PII_DEFAULT ? t('settings.pii.defaultPolicy') : (pii.policies[id]?.name || id)

    const providerPolicy = (providerId: string) => {
        const p = pii.provider_policies[providerId]
        return p && (p === PII_EXEMPT || pii.policies[p]) ? p : PII_DEFAULT
    }
    const setProviderPolicy = (providerId: string, policyId: string) => {
        const next = { ...pii.provider_policies }
        if (!policyId || policyId === PII_DEFAULT) delete next[providerId]
        else next[providerId] = policyId
        pii.provider_policies = next
    }
    const providersOf = (policyId: string) =>
        providers.value.filter(p => providerPolicy(p.id) === policyId)

    // --- per-agent policies (docs/design/pii-agent-policies.md) ---
    // The agent's own choice: a policy id, PII_NONE, or PII_INHERIT.
    const agentPolicy = (agentId: string) => {
        const p = pii.agent_policies[agentId]
        return p && (p === PII_NONE || pii.policies[p]) ? p : PII_INHERIT
    }
    const setAgentPolicy = (agentId: string, policyId: string) => {
        const next = { ...pii.agent_policies }
        if (!policyId || policyId === PII_INHERIT) delete next[agentId]
        else next[agentId] = policyId
        pii.agent_policies = next
    }
    // The policy the agent ends up with (PII_NONE when none).
    const effectiveAgentPolicy = (agentId: string) => {
        const own = agentPolicy(agentId)
        return own === PII_INHERIT ? pii.default_agent_policy : own
    }
    const agentsOf = (policyId: string) =>
        agents.value.filter(a => effectiveAgentPolicy(a.id) === policyId)

    // --- per-policy rule options (missing = rule default) ---
    const overridesOf = (policy: PiiPolicy, kind: PiiRuleKind) =>
        kind === 'builtin' ? policy.builtin_overrides
            : kind === 'custom' ? policy.custom_overrides : policy.detector_overrides
    const ruleOption = (policy: PiiPolicy, kind: PiiRuleKind, id: string): PiiRuleOptions =>
        overridesOf(policy, kind)[id] || {}
    // Pattern rules are on unless turned off (built-in rules added later ship
    // off: enabled_by_default false); detector entities are off unless turned on.
    const ruleEnabled = (policy: PiiPolicy, kind: PiiRuleKind, id: string) => {
        if (kind === 'detector') return ruleOption(policy, kind, id).enabled === true
        const byDefault = kind === 'builtin' ? (builtinRules.value.find(r => r.id === id)?.enabled_by_default ?? true) : true
        return ruleOption(policy, kind, id).enabled ?? byDefault
    }
    const ruleAction = (policy: PiiPolicy, kind: PiiRuleKind, id: string) =>
        ruleOption(policy, kind, id).action || policy.mode
    const setRuleOption = (policy: PiiPolicy, kind: PiiRuleKind, id: string, key: keyof PiiRuleOptions, val: any) => {
        const map = overridesOf(policy, kind)
        map[id] = { ...(map[id] || {}), [key]: val }
    }
    const enabledRuleCount = (policy: PiiPolicy) =>
        builtinRules.value.filter(r => ruleEnabled(policy, 'builtin', r.id)).length
        + pii.custom_rules.filter(r => ruleEnabled(policy, 'custom', r.id)).length
        + (detector.value.available ? detector.value.entities.filter(r => ruleEnabled(policy, 'detector', r.id)).length : 0)

    const newPolicyId = () => {
        let n = Object.keys(pii.policies).length
        let id = `policy-${n}`
        while (pii.policies[id]) id = `policy-${++n}`
        return id
    }
    const createPolicy = (name: string, copyFrom: string) => {
        const id = newPolicyId()
        const base = JSON.parse(JSON.stringify(pii.policies[copyFrom] || emptyPolicy(name))) as PiiPolicy
        pii.policies = { ...pii.policies, [id]: { ...base, name } }
        return id
    }
    const deletePolicy = (id: string) => {
        if (id === PII_DEFAULT) return
        const { [id]: _removed, ...rest } = pii.policies
        pii.policies = rest
        // Its providers go back to Default.
        pii.provider_policies = Object.fromEntries(
            Object.entries(pii.provider_policies).filter(([, p]) => p !== id)
        )
        // Its agents go back to the default agent policy.
        pii.agent_policies = Object.fromEntries(
            Object.entries(pii.agent_policies).filter(([, p]) => p !== id)
        )
        if (pii.default_agent_policy === id) pii.default_agent_policy = PII_NONE
    }
    // Puts the policies and their assignments back as they were, for a change
    // the server refused.
    const snapshotPolicies = () => {
        const { policies, custom_rules, provider_policies, agent_policies, default_agent_policy } = pii
        const before = JSON.parse(JSON.stringify({ policies, custom_rules, provider_policies, agent_policies, default_agent_policy }))
        return () => { Object.assign(pii, before) }
    }
    const deleteCustomRule = (ruleId: string) => {
        pii.custom_rules = pii.custom_rules.filter(r => r.id !== ruleId)
        for (const p of Object.values(pii.policies)) delete p.custom_overrides[ruleId]
    }

    const buildConfig = () => {
        const rules = pii.custom_rules
            .map(r => ({ ...r, patterns: r.patterns.map(p => p.trim()).filter(Boolean) }))
            .filter(r => r.name.trim() || r.patterns.length || r.terms?.length)
        const ids = new Set(rules.map(r => r.id))
        const policies: Record<string, PiiPolicy> = {}
        for (const [id, p] of Object.entries(pii.policies)) {
            policies[id] = {
                ...p,
                name: id === PII_DEFAULT ? 'Default' : (p.name || '').trim() || policyLabel(id),
                custom_overrides: Object.fromEntries(Object.entries(p.custom_overrides).filter(([rid]) => ids.has(rid))),
            }
        }
        const config: Record<string, any> = { enabled: pii.enabled, custom_rules: rules, policies }
        // Without the provider list the assignments are not resent, so a failed
        // load can never wipe them.
        if (providersLoaded.value) config.provider_policies = pii.provider_policies
        // Same for agents.
        if (agentsLoaded.value) config.agent_policies = pii.agent_policies
        config.default_agent_policy = pii.default_agent_policy
        return config
    }

    const load = async () => {
        // A second page of the same settings shows what is already loaded while it refreshes.
        loading.value = !loaded.value
        const savesBefore = saveCount
        const savingAtStart = !!running
        const before = JSON.stringify(pii)
        const canReadProviders = useCan('manage_llm') || useCanAny('manage_llm', 'llm_provider')
        try {
            const [settingsRes, rulesRes, providersRes, agentsRes] = await Promise.all([
                useMyFetch('/api/organization/settings'),
                useMyFetch('/api/organization/pii/builtin-rules'),
                canReadProviders ? useMyFetch('/api/llm/providers') : null,
                useMyFetch('/api/data_sources?show_all=true'),
            ])
            const cfg = (settingsRes.data.value as any)?.config?.pii_protection
            // An edit made while this was loading is newer than what was read.
            const stale = loaded.value
                && (savingAtStart || saveCount !== savesBefore || JSON.stringify(pii) !== before)
            if (cfg && !stale) {
                pii.enabled = !!cfg.enabled
                pii.custom_rules = (cfg.custom_rules || []).map((r: any) => ({
                    id: r.id || `custom-${Math.random()}`,
                    name: r.name || '',
                    patterns: r.patterns && r.patterns.length ? [...r.patterns] : [''],
                    replacement: r.replacement || '[REDACTED]',
                    // Kept as saved, so the next save never drops them.
                    terms: [...(r.terms || [])],
                    checksum: r.checksum || null,
                    context: [...(r.context || [])],
                }))
                const policies: Record<string, PiiPolicy> = {}
                for (const [id, p] of Object.entries<any>(cfg.policies || {})) {
                    policies[id] = {
                        name: p.name || id,
                        mode: p.mode || 'replace',
                        redact_context: !!p.redact_context,
                        builtin_overrides: p.builtin_overrides || {},
                        custom_overrides: p.custom_overrides || {},
                        detector_overrides: p.detector_overrides || {},
                        on_detector_error: p.on_detector_error || 'block',
                    }
                }
                if (!policies[PII_DEFAULT]) policies[PII_DEFAULT] = emptyPolicy('Default')
                pii.policies = policies
                pii.provider_policies = { ...(cfg.provider_policies || {}) }
                pii.agent_policies = { ...(cfg.agent_policies || {}) }
                pii.default_agent_policy = cfg.default_agent_policy || PII_NONE
            }
            if (agentsRes.status.value === 'success') {
                const rows = (agentsRes.data.value as any)
                const list = Array.isArray(rows) ? rows : (rows?.items || rows?.data_sources || [])
                agents.value = list
                    .map((a: any) => ({ id: String(a.id), name: a.name, type: a.type }))
                    .sort((a: any, b: any) => (a.name || '').localeCompare(b.name || ''))
                agentsLoaded.value = true
            }
            if (providersRes?.status.value === 'success') {
                providers.value = ((providersRes.data.value as any[]) || [])
                    .map(p => ({ id: String(p.id), name: p.name, provider_type: p.provider_type }))
                providersLoaded.value = true
                providersState.value = 'ok'
            } else {
                const status = (providersRes?.error?.value as any)?.statusCode
                providersState.value = !canReadProviders || status === 403 ? 'forbidden' : 'error'
                providers.value = []
                providersLoaded.value = false
            }
            builtinRules.value = (rulesRes.data.value as any)?.rules || []
            detector.value = (rulesRes.data.value as any)?.detector || { available: false, name: null, entities: [] }
            loaded.value = true
        } finally {
            loading.value = false
        }
    }

    // Resolves to whether the current settings were stored. A change made while
    // a save is in flight is saved right after it, so a quick second edit is
    // never lost, and its caller gets that second save's own result.
    const save = (): Promise<boolean> => {
        saveCount++
        if (queued) return queued
        if (!running) return runSave()
        queued = running.then(() => { queued = null; return runSave() })
        return queued
    }
    const runSave = (): Promise<boolean> => {
        running = sendSave().finally(() => { running = null })
        return running
    }
    const sendSave = async (): Promise<boolean> => {
        try {
            const res = await useMyFetch('/api/organization/settings', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ config: { pii_protection: buildConfig() } }),
            })
            if (res.status.value !== 'success') {
                const detail = (res.error?.value as any)?.data?.detail || t('settings.pii.saveError')
                throw new Error(typeof detail === 'string' ? detail : t('settings.pii.saveError'))
            }
            toast.add({ title: t('settings.pii.saved'), color: 'green', timeout: 2000 })
            return true
        } catch (e: any) {
            toast.add({ title: t('settings.pii.saveError'), description: e.message, color: 'red', timeout: 5000, icon: 'i-heroicons-exclamation-circle' })
            return false
        }
    }

    const preview = async (text: string, policyId: string) => {
        const res = await useMyFetch('/api/organization/pii/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ text, config: buildConfig(), policy_id: policyId }),
        })
        if (res.status.value !== 'success') {
            const detail = (res.error?.value as any)?.data?.detail
            throw new Error(typeof detail === 'string' ? detail : t('settings.pii.testFailed'))
        }
        return res.data.value as { text: string; matches: any[]; blocked: boolean; detector_unavailable?: boolean }
    }

    const policyIds = computed(() => Object.keys(pii.policies))

    return {
        pii, loading, loaded, providers, providersState, agents, builtinRules, detector, policyIds,
        policyLabel, providerPolicy, setProviderPolicy, providersOf,
        agentPolicy, setAgentPolicy, effectiveAgentPolicy, agentsOf,
        ruleOption, ruleEnabled, ruleAction, setRuleOption, enabledRuleCount,
        createPolicy, deletePolicy, deleteCustomRule, snapshotPolicies,
        load, save, preview,
    }
}
