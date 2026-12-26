// LLM provider types that share a behaviour. Mirrors
// backend/app/utils/llm_provider_types.py.

export const LITELLM_PROVIDER_TYPE = 'litellm'

// An admin-supplied endpoint that speaks the OpenAI API, whatever models sit behind it.
export const OPENAI_COMPATIBLE_PROVIDER_TYPES = ['custom', LITELLM_PROVIDER_TYPE] as const

export function isOpenAICompatible(type?: string | null): boolean {
    return (OPENAI_COMPATIBLE_PROVIDER_TYPES as readonly string[]).includes((type || '').toLowerCase())
}

export function isLiteLLM(type?: string | null): boolean {
    return (type || '').toLowerCase() === LITELLM_PROVIDER_TYPE
}

export type LlmModelKind = 'chat' | 'decision' | 'transcription'

// Providers with a decision API (Bedrock, Anthropic, Google and Vertex have none).
const DECISION_PROVIDER_TYPES: readonly string[] = ['openai', 'azure', ...OPENAI_COMPATIBLE_PROVIDER_TYPES, 'typesafe']
// Providers that serve decision models only, so nothing on them can chat.
const DECISION_ONLY_PROVIDER_TYPES: readonly string[] = ['typesafe']

export function servesDecisions(type?: string | null): boolean {
    return DECISION_PROVIDER_TYPES.includes(type || '')
}

export function servesOnlyDecisions(type?: string | null): boolean {
    return DECISION_ONLY_PROVIDER_TYPES.includes(type || '')
}

/** What a hand-added model can be on this provider, the usual one first. */
export function modelKindChoices(type?: string | null): LlmModelKind[] {
    if (servesOnlyDecisions(type)) return ['decision']
    return servesDecisions(type) ? ['chat', 'decision'] : ['chat']
}

// How requests are sent to a decision model. 'foundry_decision_1' is System
// One on a path of its own, for an Azure deployment whose name doesn't say so.
export type DecisionFormat = 'openai' | 'systemone' | 'foundry_decision_1'
const FOUNDRY_DECISION_PATH = '/providers/microsoft/v1/systemone'

export function defaultDecisionFormat(type?: string | null): DecisionFormat {
    return type === 'openai' || type === 'azure' ? 'openai' : 'systemone'
}

export function decisionFormatChoices(type?: string | null): DecisionFormat[] {
    if (servesOnlyDecisions(type)) return ['systemone']
    return type === 'azure' ? ['openai', 'systemone', 'foundry_decision_1'] : ['openai', 'systemone']
}

export function decisionModelConfig(format: DecisionFormat): Record<string, string> {
    return format === 'foundry_decision_1'
        ? { decision_format: 'systemone', decision_path: FOUNDRY_DECISION_PATH }
        : { decision_format: format }
}
