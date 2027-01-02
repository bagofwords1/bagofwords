import { isIndexingActive } from '~/composables/useConnectionStatus'
import { connectionShape, connectionHasTables, connectionHasTools, connectionHasFiles } from '~/composables/useConnectionCapabilities'

/**
 * State for the agent builder: the agent written as a sentence on one side,
 * one workspace on the other (components/agentBuilder/AgentBuilder.vue).
 *
 * The table, tool and file selectors all work on an existing agent, so in
 * `create` mode the agent is created as a **draft** the first time the user
 * adds something, and published by `publish()`. Nobody but its manager sees a
 * draft, and `discard()` deletes it, so closing the builder leaves nothing
 * behind. In `onboarding` mode the agent already exists and is never deleted.
 */

export type BuilderMode = 'create' | 'onboarding'
export type LineKind = 'tables' | 'tools' | 'files' | 'uploads'

export interface BuilderLine {
  key: string
  kind: LineKind
  conn: any | null
  count: number | null
  total: number | null
  todo: boolean
}


/** What to call an instruction in a list: its title, or else how it begins. */
export function instructionLabel(ins: { title?: string | null; text?: string | null }, fallback: string): string {
  const title = (ins.title || '').trim()
  if (title) return title
  const line = (ins.text || '').split('\n').map(l => l.replace(/^[#>*\-\s]+/, '').replace(/[*_`]/g, '').trim()).find(Boolean) || ''
  if (!line) return fallback
  return line.length > 48 ? line.slice(0, 47).trimEnd() + '…' : line
}

export function useAgentBuilder(opts: { mode: BuilderMode; folderId?: () => string | null | undefined }) {
  const { t } = useI18n()
  const toast = useToast()
  const { getErrorMessage } = useErrorMessage()

  const dsId = ref('')
  const agent = ref<any>(null)
  const name = ref('')
  const nameError = ref('')
  const savedName = ref('')
  const linked = ref<any[]>([])
  const orgConnections = ref<any[]>([])
  const registry = ref<Record<string, any>>({})
  const tools = ref<any[]>([])
  const uploads = ref<any[]>([])
  const tableCounts = reactive<Record<string, { selected: number; total: number }>>({})
  const instructions = ref<any[]>([])
  const active = ref<string>('pick')
  const loading = ref(false)
  const creating = ref(false)
  const publishing = ref(false)
  const busyConnections = reactive<Record<string, boolean>>({})
  const learning = ref(false)
  const learnMessage = ref<{ kind: 'error' | 'info'; text: string } | null>(null)
  // The instruction being written. Kept here, not in the instructions view, so
  // switching lines never loses an unsaved edit.
  const editing = ref<{ id: string | null; title: string; text: string; references: any[] } | null>(null)
  const selectedInstructionId = ref<string | null>(null)
  // A draft exists only in create mode, and only once something was added.
  const isDraft = computed(() => opts.mode === 'create' && !!dsId.value)
  const savingInstruction = ref(false)
  // The user asked to upload files: the uploads step exists before any file does.
  const wantUploads = ref(false)
  // Anything the user would lose by closing: a typed name, an instruction
  // being written, or a draft (existing or on its way).
  const hasUnsavedInstruction = computed(() => {
    const draft = editing.value
    if (!draft) return false
    if (!draft.id) return !!draft.text.trim() || !!draft.title.trim()
    const original = instructions.value.find(i => i.id === draft.id)
    return (original?.text || '') !== draft.text || (original?.title || '') !== draft.title
  })
  const isDirty = computed(() => opts.mode === 'create' && (!!dsId.value || creating.value || !!name.value.trim() || hasUnsavedInstruction.value))

  // A connection row may carry its own data_shape; it wins over the registry.
  const shapes = computed(() => registry.value as Record<string, any>)
  const withShape = (c: any) => (c?.data_shape ? { ...shapes.value, [c.type]: { data_shape: c.data_shape } } : shapes.value)
  const shapeOf = (c: any) => connectionShape(c, withShape(c)) || 'tables'
  const hasTables = (c: any) => connectionHasTables(c, withShape(c)) || !connectionShape(c, withShape(c))
  const hasTools = (c: any) => connectionHasTools(c, withShape(c))
  const hasFiles = (c: any) => connectionHasFiles(c, withShape(c))

  // Connections in the order they were picked (the wizard walks them in that
  // order); anything not picked here keeps the server's order, after them.
  const pickOrder = ref<string[]>([])
  const orderedLinked = computed(() => {
    const at = (c: any) => { const i = pickOrder.value.indexOf(String(c.id)); return i < 0 ? Number.MAX_SAFE_INTEGER : i }
    return [...linked.value].sort((a, b) => at(a) - at(b))
  })

  const lines = computed<BuilderLine[]>(() => {
    const out: BuilderLine[] = []
    for (const c of orderedLinked.value) {
      if (hasTables(c)) {
        const n = tableCounts[c.id]
        out.push({ key: `tables:${c.id}`, kind: 'tables', conn: c, count: n ? n.selected : null, total: n ? n.total : null, todo: !!n && n.selected === 0 })
      }
      if (hasTools(c)) {
        const rows = tools.value.filter(r => String(r.connection_id) === String(c.id))
        const on = rows.filter(r => r.is_enabled).length
        out.push({ key: `tools:${c.id}`, kind: 'tools', conn: c, count: on, total: rows.length, todo: false })
      }
      if (hasFiles(c)) out.push({ key: `files:${c.id}`, kind: 'files', conn: c, count: null, total: null, todo: false })
    }
    if (uploads.value.length || active.value === 'uploads' || wantUploads.value) {
      out.push({ key: 'uploads', kind: 'uploads', conn: null, count: uploads.value.length, total: null, todo: false })
    }
    return out
  })

  const liveInstructions = computed(() => instructions.value.filter(i => i.status === 'published'))
  const suggestions = computed(() => instructions.value.filter(i => i.status === 'draft' && i.ai_source))
  const ownDrafts = computed(() => instructions.value.filter(i => i.status === 'draft' && !i.ai_source))
  const indexingConnections = computed(() => (agent.value?.connections || []).filter((c: any) => isIndexingActive(c?.indexing)))

  async function loadRegistry() {
    if (Object.keys(registry.value).length) return
    const { data } = await useMyFetch('/available_data_sources', { method: 'GET' })
    const map: Record<string, any> = {}
    for (const entry of ((data.value as any[]) || [])) map[entry.type] = entry
    registry.value = map
  }

  async function loadOrgConnections() {
    const { data } = await useMyFetch('/connections', { method: 'GET' })
    // Only connections an agent can actually be built on: linking needs
    // `create_data_sources` on each one, so anything else would fail on add.
    orgConnections.value = ((data.value as any[]) || []).filter(c => useCan('create_data_sources', { type: 'connection', id: c.id }))
  }

  async function refreshAgent() {
    if (!dsId.value) return
    const { data, error } = await useMyFetch(`/data_sources/${dsId.value}`, { method: 'GET' })
    if (error.value || !data.value) return
    agent.value = data.value
  }

  async function refreshLinked() {
    if (!dsId.value) { linked.value = []; return }
    const { data, error } = await useMyFetch(`/data_sources/${dsId.value}/connections`, { method: 'GET' })
    if (!error.value) linked.value = (data.value as any[]) || []
  }

  async function refreshTableCount(connectionId: string) {
    if (!dsId.value) return
    const { data, error } = await useMyFetch(`/data_sources/${dsId.value}/full_schema`, {
      method: 'GET', query: { page: 1, page_size: 1, connection_filter: connectionId },
    })
    const body = data.value as any
    if (error.value || !body) return
    // The connection's own counts. `selected_count` / `total_tables` are the
    // whole agent's, and would repeat the same number on every line.
    tableCounts[connectionId] = {
      selected: Number(body.scoped_selected_count ?? body.selected_count) || 0,
      total: Number(body.scoped_total ?? body.total) || 0,
    }
  }

  async function refreshTools() {
    if (!dsId.value) { tools.value = []; return }
    const { data, error } = await useMyFetch(`/data_sources/${dsId.value}/tools`, { method: 'GET' })
    if (!error.value) tools.value = (data.value as any[]) || []
  }

  async function refreshUploads() {
    if (!dsId.value) { uploads.value = []; return }
    const { data, error } = await useMyFetch(`/data_sources/${dsId.value}/files`, { method: 'GET' })
    if (!error.value) uploads.value = (data.value as any[]) || []
  }

  async function refreshInstructions() {
    if (!dsId.value) { instructions.value = []; return }
    const { data, error } = await useMyFetch('/instructions', {
      method: 'GET',
      query: { data_source_ids: dsId.value, include_global: false, include_drafts: true, include_own: true, limit: 100 },
    })
    if (error.value) return
    const items = ((data.value as any)?.items || []) as any[]
    instructions.value = items.filter(i => i.status !== 'archived')
    if (selectedInstructionId.value && !instructions.value.some(i => i.id === selectedInstructionId.value)) selectedInstructionId.value = null
  }

  async function refreshCounts() {
    await Promise.all([
      ...linked.value.filter(hasTables).map(c => refreshTableCount(String(c.id))),
      refreshTools(),
      refreshUploads(),
    ])
  }

  async function refreshAll() {
    await Promise.all([refreshAgent(), refreshLinked()])
    await Promise.all([refreshCounts(), refreshInstructions()])
  }

  /** Open the builder on an agent that already exists (onboarding). */
  async function load(id: string) {
    loading.value = true
    dsId.value = id
    try {
      await loadRegistry()
      await refreshAll()
      name.value = agent.value?.name || ''
      savedName.value = name.value
    } finally {
      loading.value = false
    }
  }

  /** Start empty (create mode). */
  async function start() {
    loading.value = true
    try {
      await Promise.all([loadRegistry(), loadOrgConnections()])
    } finally {
      loading.value = false
    }
  }

  function firstDataLine() {
    return lines.value[0]?.key || null
  }

  async function postAgent(body: Record<string, any>) {
    const res = await useMyFetch('/data_sources', { method: 'POST', body })
    const status = Number((res.error.value as any)?.statusCode || (res.error.value as any)?.status || 0)
    return { data: res.data.value as any, error: res.error.value, status }
  }

  /**
   * Make sure the draft exists. With a name typed, that name is used and a
   * clash is reported on the name field; with none, a placeholder is tried
   * until one is free, so adding a connection never demands a name first.
   */
  async function ensureAgent(connectionIds: string[] = []): Promise<string | null> {
    if (dsId.value) return dsId.value
    // One creation at a time: a second caller (an instruction saved while a
    // connection is being added, or a close) waits for the same draft.
    if (pendingCreate) return pendingCreate
    pendingCreate = createDraft(connectionIds).finally(() => { pendingCreate = null })
    return pendingCreate
  }

  let pendingCreate: Promise<string | null> | null = null

  async function createDraft(connectionIds: string[]): Promise<string | null> {
    creating.value = true
    nameError.value = ''
    try {
      const typed = name.value.trim()
      const base = t('agentBuilder.untitled')
      const candidates = typed ? [typed] : [base, ...Array.from({ length: 8 }, (_, i) => `${base} ${i + 2}`), `${base} ${Date.now().toString(36)}`]
      for (const candidate of candidates) {
        const { data, error, status } = await postAgent({
          name: candidate,
          folder_id: opts.folderId?.() || null,
          connection_ids: connectionIds,
          use_llm_sync: true,
          is_public: false,
          kind: 'agent',
          publish_status: 'draft',
        })
        if (!error && data?.id) {
          dsId.value = data.id
          agent.value = data
          savedName.value = candidate
          // The creator now manages this agent: the session's per-resource
          // permissions have to learn that before the selectors are shown.
          try { await useAuth().getSession() } catch { /* the next refresh picks it up */ }
          await refreshAll()
          return dsId.value
        }
        if (status === 409 && !typed) continue
        if (status === 409) nameError.value = t('agentBuilder.nameTaken')
        else toast.add({ title: t('agentBuilder.errors.create'), description: getErrorMessage(error), color: 'red' })
        return null
      }
      toast.add({ title: t('agentBuilder.errors.create'), color: 'red' })
      return null
    } finally {
      creating.value = false
    }
  }

  async function addConnection(conn: any): Promise<boolean> {
    const id = String(conn.id)
    if (busyConnections[id] || linked.value.some(c => String(c.id) === id)) return false
    busyConnections[id] = true
    try {
      if (!dsId.value) {
        if (!(await ensureAgent([id]))) return false
      } else {
        const res = await useMyFetch(`/data_sources/${dsId.value}/connections/${id}`, { method: 'POST' })
        if (res.error.value) {
          toast.add({ title: t('agentBuilder.errors.link', { name: conn.name }), description: getErrorMessage(res.error.value), color: 'red' })
          return false
        }
        // Linking later does not discover tools the way creation does.
        if (hasTools(conn)) await useMyFetch(`/connections/${id}/refresh-tools`, { method: 'POST' })
        await refreshAll()
      }
      const line = lines.value.find(l => l.conn && String(l.conn.id) === id)
      if (line) active.value = line.key
      return true
    } finally {
      busyConnections[id] = false
    }
  }

  /**
   * Make the agent's connections exactly `ids`: the pick screen chooses
   * several at once and applies them on "Next". The first pick creates the
   * draft with all of them; later ones link what was added and unlink what
   * was dropped.
   */
  async function setConnections(ids: string[]): Promise<boolean> {
    const want = new Set(ids.map(String))
    pickOrder.value = ids.map(String)
    const have = new Set(linked.value.map(c => String(c.id)))
    const add = [...want].filter(id => !have.has(id))
    const drop = [...have].filter(id => !want.has(id))
    if (!add.length && !drop.length) return true
    if (!dsId.value) return !!(await ensureAgent(add))
    let ok = true
    for (const id of add) {
      const conn = orgConnections.value.find(c => String(c.id) === id) || { id, name: id }
      const res = await useMyFetch(`/data_sources/${dsId.value}/connections/${id}`, { method: 'POST' })
      if (res.error.value) {
        toast.add({ title: t('agentBuilder.errors.link', { name: conn.name }), description: getErrorMessage(res.error.value), color: 'red' })
        ok = false
        continue
      }
      // Linking later does not discover tools the way creation does.
      if (hasTools(conn)) await useMyFetch(`/connections/${id}/refresh-tools`, { method: 'POST' })
    }
    for (const id of drop) {
      const conn = linked.value.find(c => String(c.id) === id) || { id, name: id }
      const res = await useMyFetch(`/data_sources/${dsId.value}/connections/${id}`, { method: 'DELETE' })
      if (res.error.value) {
        toast.add({ title: t('agentBuilder.errors.unlink', { name: conn.name }), description: getErrorMessage(res.error.value), color: 'red' })
        ok = false
      } else delete tableCounts[id]
    }
    await refreshAll()
    return ok
  }

  async function removeConnection(conn: any): Promise<boolean> {
    const id = String(conn.id)
    if (!dsId.value || busyConnections[id]) return false
    busyConnections[id] = true
    try {
      const res = await useMyFetch(`/data_sources/${dsId.value}/connections/${id}`, { method: 'DELETE' })
      if (res.error.value) {
        toast.add({ title: t('agentBuilder.errors.unlink', { name: conn.name }), description: getErrorMessage(res.error.value), color: 'red' })
        return false
      }
      delete tableCounts[id]
      if (active.value.endsWith(`:${id}`)) active.value = 'pick'
      await refreshAll()
      return true
    } finally {
      busyConnections[id] = false
    }
  }

  /** Push a changed name to an agent that already exists. */
  async function saveName(): Promise<boolean> {
    const next = name.value.trim()
    // An existing agent keeps its name when the field is emptied.
    if (dsId.value && !next && opts.mode === 'onboarding') { name.value = savedName.value; nameError.value = ''; return true }
    if (!dsId.value || !next || next === savedName.value) return true
    const res = await useMyFetch(`/data_sources/${dsId.value}`, { method: 'PUT', body: { name: next } })
    if (res.error.value) {
      const status = Number((res.error.value as any)?.statusCode || (res.error.value as any)?.status || 0)
      nameError.value = status === 409 ? t('agentBuilder.nameTaken') : getErrorMessage(res.error.value, t('agentBuilder.errors.rename'))
      return false
    }
    nameError.value = ''
    savedName.value = next
    return true
  }

  /** Create (or publish the draft). Returns the agent id, or null on failure. */
  /**
   * Create (or publish the draft), then share it: `isPublic` opens it to the
   * whole organization, `invitees` get query access. A failed invite does not
   * undo the agent; it is reported and can be redone from the agent's page.
   */
  async function publish(share: { isPublic?: boolean; invitees?: { principal_type: string; principal_id: string }[] } = {}): Promise<string | null> {
    const id = await publishAgent(!!share.isPublic)
    if (!id || !share.invitees?.length) return id
    const results = await Promise.all(share.invitees.map(p => useMyFetch(`/data_sources/${id}/members`, { method: 'POST', body: { ...p } })))
    if (results.some(r => r.error.value)) toast.add({ title: t('agentBuilder.errors.invite'), color: 'orange' })
    return id
  }

  /** Whether this is the first agent this person has made: they own no other
   *  one. Installed samples and unfinished drafts are not counted. */
  async function isFirstAgent(id: string): Promise<boolean> {
    const me = String((useAuth().data.value as any)?.id || '')
    if (!me) return false
    const [list, demos] = await Promise.all([
      useMyFetch('/data_sources', { method: 'GET' }),
      useMyFetch('/data_sources/demos', { method: 'GET' }),
    ])
    if (list.error.value) return false
    // An installed sample is found by its connection, and an agent built on
    // that same connection can be reported in its place: go by the sample's
    // name as well, so the sample itself is never counted as the person's own.
    const installed = ((demos.data.value as any[]) || []).filter(d => d.installed)
    const sampleIds = new Set(installed.map(d => String(d.installed_data_source_id || '')))
    const sampleNames = new Set(installed.map(d => String(d.name || '')))
    return !((list.data.value as any[]) || []).some(d =>
      String(d.id) !== String(id) && String(d.owner_user_id || '') === me && d.publish_status !== 'draft' && d.kind !== 'connector'
      && !sampleIds.has(String(d.id)) && !sampleNames.has(String(d.name || '')))
  }

  async function publishAgent(isPublic: boolean): Promise<string | null> {
    const finalName = name.value.trim()
    if (!finalName) { nameError.value = t('agentBuilder.nameRequired'); return null }
    if (publishing.value) return null
    publishing.value = true
    nameError.value = ''
    try {
      // A draft on its way is the agent to publish, not a reason for a second one.
      if (pendingCreate) await pendingCreate
      if (!dsId.value) {
        // Nothing was added: a connectionless agent, created in one call.
        const { data, error, status } = await postAgent({
          name: finalName, folder_id: opts.folderId?.() || null, connection_ids: [], use_llm_sync: false, is_public: isPublic, kind: 'agent',
        })
        if (error || !data?.id) {
          if (status === 409) nameError.value = t('agentBuilder.nameTaken')
          else toast.add({ title: t('agentBuilder.errors.create'), description: getErrorMessage(error), color: 'red' })
          return null
        }
        dsId.value = data.id
        try { await useAuth().getSession() } catch { /* non-fatal */ }
        return data.id
      }
      const res = await useMyFetch(`/data_sources/${dsId.value}`, { method: 'PUT', body: { name: finalName, publish_status: 'published', is_public: isPublic } })
      if (res.error.value) {
        const status = Number((res.error.value as any)?.statusCode || (res.error.value as any)?.status || 0)
        if (status === 409) nameError.value = t('agentBuilder.nameTaken')
        else toast.add({ title: t('agentBuilder.errors.publish'), description: getErrorMessage(res.error.value), color: 'red' })
        return null
      }
      savedName.value = finalName
      return dsId.value
    } finally {
      publishing.value = false
    }
  }

  /** Throw the draft away. True when nothing is left behind. */
  async function discard(): Promise<boolean> {
    // A draft still being created is waited for, so it can be cleaned up too.
    if (pendingCreate) { try { await pendingCreate } catch { /* nothing was created */ } }
    if (!isDraft.value) return true
    const res = await useMyFetch(`/data_sources/${dsId.value}`, { method: 'DELETE' })
    if (res.error.value) {
      toast.add({ title: t('agentBuilder.errors.discard'), description: getErrorMessage(res.error.value), color: 'red' })
      return false
    }
    dsId.value = ''
    return true
  }

  /**
   * Save the instruction being written. Lives here, not in the instructions
   * view, so "Create agent" can save it from any workspace. Returns false
   * when there was something to save and it could not be saved.
   */
  async function saveEditing(): Promise<boolean> {
    const draft = editing.value
    if (!draft) return true
    const text = draft.text.trim()
    if (!text) { if (!draft.id) editing.value = null; return true }
    if (savingInstruction.value) return false
    savingInstruction.value = true
    try {
      // Writing an instruction is one of the things that brings the agent into being.
      const id = await ensureAgent()
      if (!id) return false
      const title = draft.title.trim() || null
      const res = draft.id
        ? await useMyFetch(`/instructions/${draft.id}`, { method: 'PUT', body: { title, text, references: draft.references } })
        : await useMyFetch('/instructions', {
            method: 'POST',
            body: { title, text, status: 'published', category: 'general', load_mode: 'always', data_source_ids: [id], references: draft.references },
          })
      if (res.error.value) {
        toast.add({ title: t('agentBuilder.instructions.saveFailed'), description: getErrorMessage(res.error.value), color: 'red' })
        return false
      }
      const savedId = (res.data.value as any)?.id || draft.id
      editing.value = null
      await refreshInstructions()
      if (savedId) selectedInstructionId.value = savedId
      await ensurePrimary(savedId)
      return true
    } finally {
      savingInstruction.value = false
    }
  }

  // The agent's page opens on its primary instruction. The first instruction
  // to go live takes that place, as the old wizard's single instruction did.
  async function ensurePrimary(instructionId?: string | null) {
    if (!instructionId || !dsId.value || agent.value?.primary_instruction_id) return
    if (!liveInstructions.value.some(i => i.id === instructionId)) return
    const res = await useMyFetch(`/data_sources/${dsId.value}`, { method: 'PUT', body: { primary_instruction_id: instructionId } })
    if (!res.error.value) await refreshAgent()
  }

  /**
   * "Learn with AI": today's generation, run only when asked. It writes the
   * agent's description and starter questions and suggests an instruction.
   * The request is not tied to any view, so the user keeps working meanwhile.
   */
  async function learn(beforeRun?: () => Promise<boolean>) {
    if (learning.value) return
    learnMessage.value = null
    if (!linked.value.length) { learnMessage.value = { kind: 'info', text: t('agentBuilder.instructions.learnNeedsData') }; return }
    learning.value = true
    try {
      if (beforeRun && !(await beforeRun())) return
      if (agent.value?.use_llm_sync === false) {
        await useMyFetch(`/data_sources/${dsId.value}`, { method: 'PUT', body: { use_llm_sync: true } })
      }
      const before = new Set(instructions.value.map(i => i.id))
      const res = await useMyFetch(`/data_sources/${dsId.value}/llm_sync`, { method: 'POST' })
      const body = res.data.value as any
      await Promise.all([refreshInstructions(), refreshAgent()])
      const suggestedId = body?.onboarding_instruction?.id
      // The endpoint answers 200 even when the model call failed, so success
      // is "an instruction came back", not the status code.
      if (res.error.value || !suggestedId) {
        learnMessage.value = { kind: 'error', text: t('agentBuilder.instructions.learnFailed') }
        return
      }
      if (!editing.value) selectedInstructionId.value = suggestedId
      if (!before.has(suggestedId)) learnMessage.value = { kind: 'info', text: t('agentBuilder.instructions.learnDone') }
    } finally {
      learning.value = false
    }
  }

  /**
   * Learn with AI, and put what it wrote to use at once: inside the builder
   * nothing waits for approval, because the person can read, edit or undo it
   * right there. Returns the ids of the instructions it added.
   */
  async function learnAndApply(): Promise<string[]> {
    const before = new Set(instructions.value.map(i => i.id))
    await learn()
    const fresh = suggestions.value.filter(i => !before.has(i.id))
    if (!fresh.length) return []
    await Promise.all(fresh.map(i => useMyFetch(`/instructions/${i.id}`, { method: 'PUT', body: { status: 'published', is_seen: true } })))
    await refreshInstructions()
    learnMessage.value = null
    editing.value = null
    selectedInstructionId.value = fresh[0].id
    return fresh.map(i => i.id)
  }

  async function removeInstructions(ids: string[]) {
    await Promise.all(ids.map(id => useMyFetch(`/instructions/${id}`, { method: 'DELETE' })))
    if (ids.includes(selectedInstructionId.value as any)) selectedInstructionId.value = null
    await refreshInstructions()
  }

  function reset() {
    dsId.value = ''
    agent.value = null
    name.value = ''
    savedName.value = ''
    nameError.value = ''
    linked.value = []
    tools.value = []
    uploads.value = []
    instructions.value = []
    for (const k of Object.keys(tableCounts)) delete tableCounts[k]
    active.value = 'pick'
    editing.value = null
    selectedInstructionId.value = null
    learning.value = false
    learnMessage.value = null
    wantUploads.value = false
    pickOrder.value = []
  }

  return {
    mode: opts.mode, dsId, agent, name, nameError, linked, orgConnections, registry, tools, uploads, tableCounts, instructions,
    active, loading, creating, publishing, busyConnections, learning, learnMessage, editing, selectedInstructionId, isDraft, isDirty, hasUnsavedInstruction, savingInstruction, wantUploads,
    lines, liveInstructions, suggestions, ownDrafts, indexingConnections,
    shapeOf, hasTables, hasTools, hasFiles,
    load, start, reset, firstDataLine, ensureAgent, addConnection, removeConnection, setConnections, saveName, publish, isFirstAgent, discard, learn, learnAndApply, removeInstructions, saveEditing, ensurePrimary,
    loadOrgConnections, refreshAgent, refreshLinked, refreshTableCount, refreshTools, refreshUploads, refreshInstructions, refreshCounts, refreshAll,
  }
}

export type AgentBuilderStore = ReturnType<typeof useAgentBuilder>
