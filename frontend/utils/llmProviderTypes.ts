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
