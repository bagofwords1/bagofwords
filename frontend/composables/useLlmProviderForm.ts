import { computed, reactive, ref, toRaw, watch } from 'vue'
import {
    defaultDecisionFormat,
    isLiteLLM,
    modelKindChoices,
    type LlmModelKind,
} from '~/utils/llmProviderTypes'
import {
    duplicateModelIds,
    freeProviderName,
    hasChatModel,
    hasModelsToSave,
    missingFields,
    newCredentials,
    providerDisplayName,
    requiredFields,
    savedCredentials,
    savedHeaderRows,
    sentCredentials,
    sentModels,
    type Credentials,
    type ForwardRow,
    type HeaderRow,
    type ModelRow,
} from '~/utils/llmProviderForm'

export type ProviderTypeOption = { type: string; name: string }
type CatalogModel = {
    model_id: string
    name: string
    provider_type: string
    model_kind?: LlmModelKind
    supports_vision?: boolean
    supports_image_generation?: boolean
    context_window_tokens?: number | null
}
export type OrgProvider = {
    id: string
    name: string
    provider_type: string
    additional_config?: Record<string, any> | null
    models: any[]
}
type TestResult = { ok: boolean; message: string }

const clone = <T>(value: T): T => JSON.parse(JSON.stringify(toRaw(value)))

/**
 * One LLM provider being added or edited: its fields, its models, the
 * connection test and the save. The settings dialog and onboarding differ in
 * layout only; both render this state with LLMProviderConnectionFields and
 * LLMProviderModelsTable.
 *
 * `needsChatModel`: the organization's first provider has to have a model the
 * agent can talk with.
 */
export function useLlmProviderForm(options: { needsChatModel?: boolean } = {}) {
    const { t } = useI18n()
    const { getErrorMessage } = useErrorMessage()

    const types = ref<ProviderTypeOption[]>([])
    const catalog = ref<CatalogModel[]>([])
    const providers = ref<OrgProvider[]>([])

    const type = ref('')
    // The saved provider being edited; null while adding one.
    const saved = ref<OrgProvider | null>(null)
    const name = ref('')
    const credentials = ref<Credentials>({})
    const models = ref<ModelRow[]>([])
    const headers = ref<HeaderRow[]>([])
    const forwards = ref<ForwardRow[]>([])
    // What was ticked and removed in a LiteLLM proxy's list.
    const proxySelection = ref<{ add: string[]; remove: string[] }>({ add: [], remove: [] })
    const proxyLoaded = ref(false)

    const testing = ref(false)
    const saving = ref(false)
    const testResult = ref<TestResult | null>(null)

    let rowSeq = 0
    const rowKey = () => `row-${rowSeq += 1}`

    async function load() {
        const [typesRes, providersRes, modelsRes] = await Promise.all([
            useMyFetch('/api/llm/available_providers'),
            useMyFetch('/api/llm/providers'),
            useMyFetch('/api/llm/available_models'),
        ])
        types.value = ((typesRes.data.value as any[]) || []).map(p => ({ type: p.type, name: providerDisplayName(p.name) }))
        providers.value = (providersRes.data.value as OrgProvider[]) || []
        catalog.value = (modelsRes.data.value as CatalogModel[]) || []
    }

    async function loadProviders() {
        const res = await useMyFetch('/api/llm/providers')
        providers.value = (res.data.value as OrgProvider[]) || []
    }

    function clear() {
        type.value = ''
        saved.value = null
        name.value = ''
        credentials.value = {}
        models.value = []
        headers.value = []
        forwards.value = []
        proxySelection.value = { add: [], remove: [] }
        proxyLoaded.value = false
        testResult.value = null
    }

    function startNew(providerType: string) {
        clear()
        type.value = providerType
        name.value = freeProviderName(typeName.value, providers.value.map(p => p.name))
        credentials.value = newCredentials(providerType)
        // A new provider starts with every model we know for it.
        models.value = catalog.value.filter(m => m.provider_type === providerType).map(m => ({
            key: rowKey(),
            model_id: m.model_id,
            name: m.name,
            draft: false,
            is_custom: false,
            is_preset: true,
            is_enabled: true,
            kind: m.model_kind || 'chat',
            image: !!m.supports_image_generation,
            decisionFormat: defaultDecisionFormat(providerType),
            supports_vision: !!m.supports_vision,
            supports_vision_override: null,
            context_window_tokens: m.context_window_tokens ?? null,
            context_window_tokens_override: null,
        }))
    }

    function startEdit(provider: OrgProvider) {
        clear()
        type.value = provider.provider_type
        saved.value = clone(provider)
        name.value = provider.name
        credentials.value = savedCredentials(provider.provider_type, provider.additional_config)
        const rows = savedHeaderRows(provider.additional_config)
        headers.value = rows.headers
        forwards.value = rows.forwards
        models.value = (provider.models || []).map(m => ({
            key: rowKey(),
            id: m.id,
            model_id: m.model_id,
            name: m.name || m.model_id,
            draft: false,
            is_custom: !!m.is_custom,
            is_preset: !!m.is_preset,
            is_enabled: !!m.is_enabled,
            is_default: !!m.is_default,
            kind: m.model_kind || 'chat',
            image: !!m.supports_image_generation,
            decisionFormat: defaultDecisionFormat(provider.provider_type),
            config: m.config ?? null,
            supports_vision: !!m.supports_vision,
            supports_vision_override: m.supports_vision_override ?? null,
            context_window_tokens: m.context_window_tokens ?? null,
            context_window_tokens_override: m.context_window_tokens_override ?? null,
        }))
    }

    const typeName = computed(() => types.value.find(p => p.type === type.value)?.name || type.value)
    const isNew = computed(() => !saved.value)
    const kinds = computed(() => modelKindChoices(type.value))
    const required = computed(() => requiredFields(type.value, credentials.value))
    const missing = computed(() => missingFields(type.value, credentials.value, !isNew.value))

    function addModel() {
        models.value.push({
            key: rowKey(),
            model_id: '',
            name: '',
            draft: true,
            is_custom: true,
            is_preset: false,
            is_enabled: true,
            kind: kinds.value[0]!,
            image: false,
            decisionFormat: defaultDecisionFormat(type.value),
            supports_vision: false,
            supports_vision_override: null,
            context_window_tokens: null,
            context_window_tokens_override: null,
        })
    }

    function removeModel(row: ModelRow) {
        models.value = models.value.filter(m => m.key !== row.key)
    }

    // An admin's own choice, kept when the catalog changes.
    function setVision(row: ModelRow, value: boolean) {
        row.supports_vision = value
        row.supports_vision_override = value
    }

    function setContextWindow(row: ModelRow, value: string | number | null) {
        const tokens = Math.floor(Number(value))
        row.context_window_tokens = tokens > 0 ? tokens : null
        row.context_window_tokens_override = row.context_window_tokens
    }

    // How many models a new LiteLLM provider would be saved with.
    const proxyModelCount = computed(() => new Set([
        ...proxySelection.value.add,
        ...models.value.filter(m => m.is_enabled && m.model_id.trim()).map(m => m.model_id.trim()),
    ]).size)

    const duplicates = computed(() => duplicateModelIds(models.value))
    const hasModels = computed(() => hasModelsToSave(type.value, models.value, proxySelection.value.add))

    /** Why this can't be saved yet, or null. */
    const blocker = computed<string | null>(() => {
        if (!type.value) return null
        if (!name.value.trim() || missing.value.length) return t('settings.llms.form.needFields')
        if (duplicates.value.length) return t('settings.llms.form.duplicateModel', { id: duplicates.value[0] })
        if (isNew.value && !hasModels.value) return t('settings.llms.form.needModel')
        if (options.needsChatModel && !hasChatModel(type.value, models.value, proxySelection.value.add)) {
            return t('settings.llms.form.needChatModel')
        }
        return null
    })
    const canTest = computed(() => !!type.value && !missing.value.length && !testing.value)
    const canSave = computed(() => !!type.value && !blocker.value && !saving.value)

    const sentCreds = () => sentCredentials(type.value, credentials.value, headers.value, forwards.value)

    function payload(purpose: 'save' | 'test') {
        const rows = sentModels(models.value, purpose)
        const typed = new Set(rows.map(m => m.model_id))
        // The server reads a proxy model's facts from the proxy. For a saved
        // provider the ticked ones are added by the sync after the save.
        const proxied = isNew.value && isLiteLLM(type.value)
            ? proxySelection.value.add.filter(id => !typed.has(id)).map(id => ({
                model_id: id, name: id, is_custom: true, is_enabled: true, is_preset: false,
            }))
            : []
        return clone({
            name: name.value.trim() || typeName.value,
            provider_type: type.value,
            credentials: sentCreds(),
            models: [...rows, ...proxied],
        })
    }

    const errorOf = (response: any) =>
        getErrorMessage(response?.error?.value || response?.error, t('errors.generic'))

    async function test(): Promise<TestResult> {
        testing.value = true
        testResult.value = null
        const asked = fingerprint.value
        let result: TestResult
        try {
            const res = await useMyFetch('/api/llm/test_connection', {
                method: 'POST',
                body: { ...payload('test'), ...(saved.value ? { provider_id: saved.value.id } : {}) },
            })
            const data = res.data.value as { success?: boolean; message?: string } | null
            result = res.status.value === 'success'
                ? {
                    ok: !!data?.success,
                    message: data?.message || t(data?.success ? 'onboarding.llm.connectionSuccess' : 'onboarding.llm.connectionFailed'),
                }
                : { ok: false, message: errorOf(res) }
        } catch (error) {
            result = { ok: false, message: getErrorMessage(error, t('errors.generic')) }
        } finally {
            testing.value = false
        }
        // An answer about values that have changed since says nothing.
        if (asked === fingerprint.value) testResult.value = result
        return result
    }

    async function save(): Promise<{ ok: boolean; name?: string; error?: string }> {
        saving.value = true
        try {
            const res = await useMyFetch(saved.value ? `/api/llm/providers/${saved.value.id}` : '/api/llm/providers', {
                method: saved.value ? 'PUT' : 'POST',
                body: payload('save'),
            })
            return res.status.value === 'success' ? { ok: true, name: (res.data.value as any)?.name } : { ok: false, error: errorOf(res) }
        } catch (error) {
            return { ok: false, error: getErrorMessage(error, t('errors.generic')) }
        } finally {
            saving.value = false
        }
    }

    // A test result speaks for the values it was run with.
    const fingerprint = computed(() => (type.value ? JSON.stringify(payload('test')) : ''))
    watch(fingerprint, () => { testResult.value = null })

    return reactive({
        types, providers, type, typeName, saved, isNew, name, credentials, models, headers, forwards,
        kinds, required, proxySelection, proxyLoaded, proxyModelCount,
        blocker, canTest, canSave, testing, saving, testResult,
        load, loadProviders, clear, startNew, startEdit, addModel, removeModel, setVision, setContextWindow,
        sentCreds, test, save,
    })
}

export type LlmProviderForm = ReturnType<typeof useLlmProviderForm>
