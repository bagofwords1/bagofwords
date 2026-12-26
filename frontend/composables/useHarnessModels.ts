// The models and agents a harness editor offers in its pickers: decision
// models (a harness's "Decision model", a decision's "Answered by"), chat
// models (a decision's "Use model" and "Answered by") and agents ("Add
// agent"). Loaded once and shared by every picker on the page.

interface Named { id: string; name: string }

export function useHarnessModels() {
  const decisionModels = useState<Named[]>('harness-decision-models', () => [])
  const chatModels = useState<Named[]>('harness-chat-models', () => [])
  const agents = useState<Named[]>('harness-agents', () => [])
  const loaded = useState<boolean>('harness-models-loaded', () => false)

  const named = (rows: any): Named[] =>
    (Array.isArray(rows) ? rows : []).map((r: any) => ({ id: String(r.id), name: String(r.name || r.model_id || r.id) }))

  async function load() {
    if (loaded.value) return
    loaded.value = true
    const [dec, chat, ds] = await Promise.all([
      useMyFetch('/llm/models', { method: 'GET', query: { kind: 'decision', is_enabled: true } }),
      useMyFetch('/llm/models', { method: 'GET', query: { kind: 'chat', is_enabled: true } }),
      useMyFetch('/data_sources', { method: 'GET' }),
    ])
    decisionModels.value = named(dec.data.value)
    chatModels.value = named(chat.data.value)
    agents.value = named(ds.data.value)
  }

  const modelName = (id: any): string =>
    [...decisionModels.value, ...chatModels.value].find(m => m.id === String(id || ''))?.name || ''

  return { decisionModels, chatModels, agents, load, modelName }
}
