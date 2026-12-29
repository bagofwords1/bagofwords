/**
 * Grouping of consecutive low-signal tool blocks in the completion stream
 * (Codex-style "worked through N steps" clusters).
 *
 * Pure functions — no Vue reactivity — so the grouping policy is unit-testable
 * and shared verbatim by the report view and the public share view.
 *
 * Policy (see PR #837 discussion):
 * - Only "chip-class" blocks group: read-only/research tools that completed
 *   successfully and carry no user-facing answer text. The allowlist is
 *   explicit — unknown tools stay visible.
 * - Deliverables (create_data, artifacts, docs), clarify, approvals, the plan
 *   note, errors, and in-flight blocks NEVER fold: content and failures must
 *   stay visible, and the live block is the user's status line.
 * - A block that carries a user-facing message (content / assistant /
 *   final_answer) NEVER folds and breaks the run — folding would hide the
 *   message. Only pure consecutive tool blocks group.
 * - ANY run of two or more consecutive chip-class blocks folds into one
 *   "live ticker" line (single morphing label while running, compact summary
 *   when settled) — one visual grammar for every run, no threshold split.
 * - Group headers are synthesized deterministically from what the run did
 *   (verb families + duration) plus the last block's LLM-generated `title`
 *   arg — no extra LLM call.
 */

// Read-only / research / bookkeeping tools that may fold into a group.
export const GROUPABLE_TOOLS = new Set<string>([
  'bow_help',
  'describe_tables',
  'describe_entity',
  'read_resources',
  'read_instruction',
  'search_instructions',
  'inspect_data',
  'list_files',
  'search_files',
  'grep_files',
  'read_file',
  'list_mcp_resources',
  'read_mcp_resource',
  'search_mcps',
  'search_tools',
  'search_agents',
  'read_report',
  'search_reports',
  'read_query',
  'run_query',
  'read_artifact',
  'read_artifact_activity',
  'list_connections',
  'get_connection',
  'search_prompts',
  'search_saved_queries',
  'search_evals',
  'get_eval_run',
  'get_eval_runs',
  'list_emails',
  'read_email',
  'search_email',
  'list_chat_messages',
  'read_chat_thread',
  'search_chat_messages',
  'web_fetch',
  'execute_mcp',
  'call_tool',
  'edit_note',
  // Browser navigation/reading/interaction are low-signal; a browsing run
  // collapses to one ticker line. browser_vision stays OUT so a screenshot
  // renders as its own card (mirrors web_fetch in / generate_image out).
  'browser_navigate',
  'browser_snapshot',
  'browser_extract',
  'browser_act',
  // Agent sandbox bookkeeping: making sure the sandbox is there and looking
  // at it. run_in_sandbox stays OUT (its output streams in its own block and
  // the files it saved are links on it), and so does delete_sandbox (it always
  // asks first, and its outcome must stay in view).
  'create_sandbox',
  'sandbox_status',
])

// Minimum consecutive chip-class blocks before a group forms. Two or more —
// a lone call renders as a normal row, everything longer becomes one ticker
// line so the page never mixes grouped and stacked grammars for runs.
export const MIN_GROUP_RUN = 2

const FAILED_STATUSES = new Set(['error', 'failed', 'stopped'])

/** Native MCP tools (mcp__<connection>__<tool>) group like execute_mcp,
    which they are rewritten into. */
function isGroupableTool(name: string | undefined): boolean {
  return !!name && (GROUPABLE_TOOLS.has(name) || name.startsWith('mcp__'))
}

/** Whether a block failed (tool error or block error). */
export function isBlockFailed(block: any): boolean {
  const te = block?.tool_execution
  return (
    FAILED_STATUSES.has(String(te?.status || '')) ||
    FAILED_STATUSES.has(String(block?.status || ''))
  )
}

/** Whether a block has finished (tool done, block closed). Failed blocks
    count as settled — they're over, not running. */
export function isBlockSettled(block: any): boolean {
  if (isBlockFailed(block)) return true
  const te = block?.tool_execution
  const teDone = !te || (te.status || '') === 'success'
  const bs = String(block?.status || '')
  return teDone && (bs === 'completed' || bs === 'success' || !!block?.completed_at)
}

/** Error taxonomy (see PR #837 review):
    - "handled":     a probe that failed but the run continued past it — amber,
                     absorbed into the group, counted on the header.
    - "actionable":  the USER must do something (sign in / connect) — never
                     folded; rendered as a call-to-action row.
    - "fatal":       nothing recovered after it (it is the last block) — red,
                     never folded.
    Returns null for non-failed blocks. */
export function classifyBlockError(block: any, isLast: boolean): 'handled' | 'actionable' | 'fatal' | null {
  if (!isBlockFailed(block)) return null
  const te = block?.tool_execution
  const text = `${te?.result_summary || ''} ${block?.content || ''}`.toLowerCase()
  if (/sign.?in|connect this|needs the user|oauth|credential|access token|401|unauthorized/.test(text)) {
    return 'actionable'
  }
  return isLast ? 'fatal' : 'handled'
}

/** Whether a block may fold into a group.

    In-flight blocks of groupable tools fold too — the group header is the
    live status line while the run works through a research phase (the
    running step's label renders in the header). Failures never fold, and
    grouping recomputes reactively, so a member that later errors pops back
    out on its own. */
export function isGroupableBlock(block: any): boolean {
  const te = block?.tool_execution
  if (!te || !isGroupableTool(te.tool_name)) return false
  if (FAILED_STATUSES.has(String(te.status || ''))) return false
  if (FAILED_STATUSES.has(String(block?.status || ''))) return false
  // A block that carries a user-facing message is content, never a chip.
  if (blockHasMessage(block)) return false
  return true
}

/** Whether a block carries user-facing message prose — block.content, the
    planner's assistant_message, or the final answer. Both the report view and
    the public share view render this text as the assistant message under the
    thinking box, so folding such a block would hide it. */
export function blockHasMessage(block: any): boolean {
  const pd = block?.plan_decision
  const hasText = (v: any) => typeof v === 'string' && v.trim() !== ''
  return hasText(block?.content) || hasText(pd?.final_answer) || hasText(pd?.assistant)
}

/** Read-only remote-server (SSH/SMB) operations run through execute_mcp; the
    operation itself says more than "Calling a tool", so label and count them
    by it ("Reading a file", "2 reads"). Shell commands stay tool calls. */
const REMOTE_READ_OPS = new Set(['read_file', 'list_directory', 'search_file', 'system_status'])
function labelToolName(block: any): string {
  const te = block?.tool_execution
  const name = te?.tool_name || ''
  if (name !== 'execute_mcp' && name !== 'call_tool' && !name.startsWith('mcp__')) return name
  const type = te?.result_json?.connection_type
  if (type !== 'remote_ssh' && type !== 'remote_smb') return name
  const op = name.startsWith('mcp__') ? name.split('__').slice(2).join('__') : te?.arguments_json?.tool_name
  return REMOTE_READ_OPS.has(op) ? op : name
}

/** Human label for a running tool, used when the block carries no LLM
    `title` arg (e.g. inspect_data/describe_tables don't take one). */
export function humanToolLabel(toolName: string): string {
  const map: Record<string, string> = {
    bow_help: 'Searching BOW docs',
    describe_tables: 'Describing tables',
    describe_entity: 'Describing entity',
    search_saved_queries: 'Searching saved queries',
    inspect_data: 'Inspecting data',
    read_resources: 'Reading resources',
    read_instruction: 'Reading instructions',
    search_instructions: 'Searching instructions',
    list_files: 'Listing files',
    search_files: 'Searching files',
    grep_files: 'Searching files',
    read_file: 'Reading a file',
    list_directory: 'Listing a folder',
    search_file: 'Searching a file',
    system_status: 'Checking server status',
    list_mcp_resources: 'Listing resources',
    read_mcp_resource: 'Reading a resource',
    search_mcps: 'Searching tools',
    search_tools: 'Searching tools',
    search_agents: 'Searching agents',
    read_report: 'Reading a session',
    search_reports: 'Searching sessions',
    read_query: 'Reading a query',
    run_query: 'Running a query',
    read_artifact: 'Reading the artifact',
    read_artifact_activity: 'Checking app activity',
    execute_mcp: 'Calling a tool',
    call_tool: 'Calling a tool',
    edit_note: 'Updating notes',
    web_fetch: 'Fetching a page',
    create_sandbox: 'Creating the sandbox',
    sandbox_status: 'Checking the sandbox',
  }
  if (toolName?.startsWith('mcp__')) return 'Calling a tool'
  return map[toolName] || 'Working'
}

/** Verb family for the header summary ("4 reads · 2 searches"). */
function verbFamily(toolName: string): string {
  if (!toolName) return 'steps'
  if (toolName === 'execute_mcp' || toolName === 'call_tool' || toolName.startsWith('mcp__')) return 'tool calls'
  if (toolName === 'edit_note') return 'note updates'
  if (toolName === 'inspect_data') return 'inspections'
  if (toolName.startsWith('search_') || toolName === 'grep_files' || toolName === 'bow_help') return 'searches'
  if (toolName.startsWith('read_') || toolName === 'web_fetch') return 'reads'
  if (toolName.startsWith('list_')) return 'lists'
  if (toolName.startsWith('describe_')) return 'lookups'
  if (toolName.startsWith('get_')) return 'lookups'
  return 'steps'
}

export interface BlockGroup {
  verification?: boolean
  id: string
  blockIds: string[]
  count: number
  /** Elapsed wall-clock across the run (earliest member start -> latest member
      end), so inter-step LLM planning time is included. Falls back to the sum
      of per-tool self-times only when members carry no timestamps. */
  durationMs: number
  /** True when the figure covers the whole run (span with every member ended,
      or — in the fallback — every non-failed member reported a duration).
      Otherwise the header omits the misleading partial figure. */
  durationComplete: boolean
  /** Handled-error members absorbed into this group (amber count on header). */
  issueCount: number
  /** Actions still awaiting query completion, separate from findings. */
  pendingCount: number
  /** "4 reads · 2 searches" */
  verbSummary: string
  /** LLM-generated `title` of the LAST block in the group, if any. */
  lastTitle: string
  /** Tool names in first-appearance order (for icon strips). */
  toolNames: string[]
  /** True while a member is still running — the header is then the live
      status line (spinner + shimmer + runningLabel). */
  active: boolean
  /** What the running member is doing: its LLM `title` arg, else a
      humanized tool label. Empty when the group is settled. */
  runningLabel: string
}

export interface BlockGrouping {
  /** blockId -> group it belongs to */
  groupOf: Record<string, BlockGroup>
  /** blockId of each group's FIRST block -> group (header render anchor) */
  headerAt: Record<string, BlockGroup>
}

function llmTitle(block: any): string {
  const te = block?.tool_execution
  const t = te?.arguments_json?.title
  return typeof t === 'string' ? t.trim() : ''
}

/** Parse an ISO/epoch timestamp to epoch ms, or null if absent/unparseable.
    Backend serializes timestamps as UTC ISO strings with a `Z` suffix, so
    Date.parse resolves them unambiguously. */
function toEpochMs(v: any): number | null {
  if (v === null || v === undefined || v === '') return null
  const t = typeof v === 'number' ? v : Date.parse(v)
  return Number.isFinite(t) ? t : null
}

/** Earliest start of a member: prefer the block span (which brackets this
    step's LLM planning + tool run — block.started_at is the plan decision's
    creation), falling back to the tool execution's own start. */
function memberStartMs(b: any): number | null {
  return toEpochMs(b?.started_at) ?? toEpochMs(b?.tool_execution?.started_at)
}

/** Latest end of a member: block completion mirrors the tool's completion;
    fall back to the tool execution's own end. */
function memberEndMs(b: any): number | null {
  return toEpochMs(b?.completed_at) ?? toEpochMs(b?.tool_execution?.completed_at)
}

// Family labels are stored as plurals; explicit singulars — a regex
// singularizer produced "1 note updat".
const SINGULAR: Record<string, string> = {
  'reads': 'read',
  'searches': 'search',
  'lists': 'list',
  'lookups': 'lookup',
  'inspections': 'inspection',
  'tool calls': 'tool call',
  'note updates': 'note update',
  'steps': 'step',
}

function buildGroup(run: any[]): BlockGroup {
  const famCounts = new Map<string, number>()
  const toolNames: string[] = []
  // Sum of per-tool self-times — the fallback when members carry no
  // timestamps (older reports / unit fixtures).
  let sumMs = 0
  let sumKnown = 0
  let okMembers = 0
  let lastTitle = ''
  let active = false
  let runningLabel = ''
  let issueCount = 0
  const pendingActions = new Set<string>()
  // Wall-clock span material: earliest member start -> latest member end.
  let minStart = Infinity
  let maxEnd = -Infinity
  let startsKnown = 0
  let endsKnown = 0
  for (const b of run) {
    if (verificationKey(b)) {
      const result = b?.tool_execution?.result_json
      const action = result?.action_id || b?.tool_execution?.arguments_json?.evidence_for_action_id || String(b.id)
      const state = result?.evidence?.update_status
      if (state === 'pending') pendingActions.add(action)
      else if (state) pendingActions.delete(action)
    }
    const name = b?.tool_execution?.tool_name || ''
    if (name && !toolNames.includes(name)) toolNames.push(name)
    const labelName = labelToolName(b)
    const fam = verbFamily(labelName)
    famCounts.set(fam, (famCounts.get(fam) || 0) + 1)
    // Every member (including a handled-error probe) counts toward the span —
    // it consumed elapsed time before the run moved on.
    const s = memberStartMs(b)
    const e = memberEndMs(b)
    if (s !== null) { startsKnown += 1; if (s < minStart) minStart = s }
    if (e !== null) { endsKnown += 1; if (e > maxEnd) maxEnd = e }
    if (isBlockFailed(b) || verificationHasIssue(b)) {
      issueCount += 1
    } else {
      okMembers += 1
      const d = Number(b?.tool_execution?.duration_ms || 0)
      if (d > 0) { sumMs += d; sumKnown += 1 }
      const t = llmTitle(b)
      if (t) lastTitle = t
      if (!isBlockSettled(b)) {
        active = true
        runningLabel = t || humanToolLabel(labelName)
      }
    }
  }
  // Prefer elapsed wall-clock over the sum of per-tool self-times. duration_ms
  // measures only each tool's own execution and excludes the LLM planning
  // between steps, so summing it makes a several-second group read as "1s".
  // The span from the first member's start to the last member's end includes
  // those inter-step gaps — the time the user actually waited. Fall back to the
  // sum only when members carry no usable timestamps.
  const spanValid = startsKnown === run.length && endsKnown > 0 && maxEnd >= minStart
  let durationMs: number
  let durationComplete: boolean
  if (spanValid) {
    durationMs = maxEnd - minStart
    // Trust the span's end only when every member reported one. A missing end
    // means a member is still in flight — but then `active` is true and the
    // duration isn't rendered anyway.
    durationComplete = endsKnown === run.length
  } else {
    durationMs = sumMs
    durationComplete = okMembers > 0 && sumKnown === okMembers
  }
  const verbSummary = Array.from(famCounts.entries())
    .sort((a, b) => b[1] - a[1])
    .map(([fam, n]) => `${n} ${n === 1 ? (SINGULAR[fam] || fam) : fam}`)
    .join(' · ')
  return {
    verification: !!verificationKey(run[0]),
    id: String(run[0]?.id ?? ''),
    blockIds: run.map((b) => String(b?.id ?? '')),
    count: run.length,
    durationMs,
    durationComplete,
    issueCount,
    pendingCount: pendingActions.size,
    verbSummary,
    lastTitle,
    toolNames,
    active,
    runningLabel,
  }
}

/** Internal verification is an explicit server-owned run, not generic browsing. */
function verificationKey(block: any): string {
  const te = block?.tool_execution
  return te?.arguments_json?._verification_group_id || te?.result_json?.verification_group_id ||
    (te?.tool_name === 'browser_navigate' && te?.arguments_json?.artifact_id ? 'opening-preview' : '')
}
function verificationHasIssue(block: any): boolean {
  if (!verificationKey(block)) return false
  const e = block?.tool_execution?.result_json?.evidence
  return !!e?.errors?.length || !!e?.result_checks?.some((c: any) => c.status === 'inconclusive') || ['failed', 'parameter_mismatch', 'data_not_acknowledged', 'no_expected_request'].includes(e?.update_status)
}

/**
 * Compute groups over an ordered, already-filtered block list.
 *
 * `breakBefore(block)` lets the caller force a group boundary in front of a
 * block for reasons outside the block itself (e.g. a steering bubble is
 * interleaved before it in the report view).
 */
export function computeBlockGroups(
  blocks: any[],
  opts?: { minRun?: number; breakBefore?: (block: any) => boolean; executionStatus?: string },
): BlockGrouping {
  const minRun = opts?.minRun ?? MIN_GROUP_RUN
  const groupOf: Record<string, BlockGroup> = {}
  const headerAt: Record<string, BlockGroup> = {}
  let run: any[] = []

  const flush = () => {
    if (run.length >= minRun || (run.length && verificationKey(run[0]))) {
      const g = buildGroup(run)
      headerAt[String(run[0]?.id ?? '')] = g
      for (const b of run) groupOf[String(b?.id ?? '')] = g
    }
    run = []
  }

  const list = blocks || []
  for (let i = 0; i < list.length; i++) {
    const b = list[i]
    if (opts?.breakBefore?.(b)) flush()
    const verification = verificationKey(b)
    const previousVerification = run.length ? verificationKey(run[0]) : ''
    if (verification) {
      if (run.length && verification !== previousVerification) flush()
      run.push(b)
      continue
    }
    // Prose remains visible in the timeline while explicit verification tools stay grouped.
    if (previousVerification && !b.tool_execution) continue
    if (previousVerification) flush()
    const te = b?.tool_execution
    const groupableTool = !!te && isGroupableTool(te.tool_name) && !blockHasMessage(b)
    const errCls = classifyBlockError(b, i === list.length - 1)
    if (errCls === 'handled' && groupableTool) {
      // Absorbed: the run continues around a handled probe failure — it is
      // counted on the header (amber) instead of fragmenting the group.
      run.push(b)
    } else if (!errCls && isGroupableBlock(b)) {
      run.push(b)
    } else {
      // Content, actionable/fatal errors, and non-groupable tools break runs.
      flush()
    }
  }
  flush()
  for (const group of Object.values(headerAt)) {
    if (!group.verification || !opts?.executionStatus) continue
    if (opts.executionStatus !== 'in_progress') {
      group.active = false
    } else {
      const end = list.findIndex(b => String(b.id) === group.blockIds[group.blockIds.length - 1])
      const waitingForNextCheck = list.slice(end + 1).every(b => !b.tool_execution && !blockHasMessage(b))
      if (waitingForNextCheck) {
        group.active = true
        group.runningLabel ||= group.lastTitle
      }
    }
  }
  return { groupOf, headerAt }
}
