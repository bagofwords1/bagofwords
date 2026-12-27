<template>
  <div class="mt-1" :data-failure-kind="(!isShell && failureLine && failureKind) || undefined">
    <RemoteShellTool v-if="isShell" :args="args.arguments || {}" :result="resultJson" :status="status"
      :progress-stage="progressStage" :run-status="runStatus" :duration="duration"
      :connection-name="resultJson.connection_name" :approval-label="approvalOutcomeLabel"
      :confirmation-target="confirmation?.arguments?._execution_target" />
    <ToolCallHeader v-if="!isShell" :tool-execution="toolExecution" :icon="remoteOpIcon || 'heroicons-server-stack'"
      :label="isRunning ? runningLabel : doneLabel" :running="isRunning"
      :expanded="isExpanded" @toggle="toggleExpanded">
      <template v-if="remoteOp" #label>
        <span :title="remoteOpPath || undefined" data-testid="remote-op-label">{{ isRunning ? runningLabel : doneLabel }}</span>
      </template>
    </ToolCallHeader>

    <!-- MCP App: the interactive UI the server attached to this tool. Shown
         open, under the status line — it is the result, not a detail. -->
    <McpAppFrame
      v-if="!isShell && isExpanded && mcpApp && appHost && props.toolExecution?.id && !isRunning"
      :tool-execution-id="props.toolExecution.id"
      :status="status"
      :connection-name="resultJson.connection_name"
    />

    <!-- Approval prompt ('ask' policy): the run is paused on this call.
         Deliberately quiet — an indented block under the status line, a
         one-line argument echo, and a row of small actions. -->
    <div
      v-if="showApprovalCard"
      class="mt-1.5 ms-1 border-s-2 border-amber-300/70 dark:border-amber-600/50 ps-2.5 py-0.5 space-y-1.5"
      data-testid="mcp-approval-card"
    >
      <div v-if="actionPreview" class="text-chat-2 text-ink" data-testid="mcp-approval-preview">
        <span
          v-if="actionEffect"
          class="me-1.5 text-2xs px-1 py-0.5 rounded"
          :class="actionEffect === 'external' || actionEffect === 'destructive' ? 'bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300' : 'bg-gray-100 dark:bg-gray-800 text-ink-muted'"
        >{{ t(`connectionTools.effect.${actionEffect}.title`) }}</span>
        <bdi>{{ actionPreview }}</bdi>
      </div>
      <div v-if="viaAgentName" class="text-chat-2 text-ink-muted" data-testid="mcp-approval-via-agent">
        {{ t('tools.mcp.viaAgent', { name: viaAgentName }) }}
      </div>
      <!-- An identical earlier call left without an answer: approving may do it twice. -->
      <div
        v-if="unconfirmedRepeat"
        class="flex items-start gap-1 text-chat-2 text-amber-700 dark:text-amber-400"
        data-testid="mcp-approval-unconfirmed-repeat"
      >
        <Icon name="heroicons-exclamation-triangle" class="w-3 h-3 mt-0.5 shrink-0" />
        <span>{{ t('tools.mcp.unconfirmedRepeat') }}</span>
      </div>
      <!-- Why a person is asked although an automatic review ran. -->
      <div v-if="reviewNote" class="text-chat-2 text-ink-muted break-words" data-testid="mcp-approval-review" :data-limited-by="reviewLimitedBy || undefined">
        {{ reviewNote }}
      </div>
      <button
        v-if="argsOneLine && !isShell"
        type="button"
        class="block max-w-full truncate text-start text-chat-2 font-mono text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300"
        :title="showArgs ? '' : argsOneLine"
        @click="showArgs = !showArgs"
      >{{ argsOneLine }}</button>
      <div v-if="isShell" class="text-chat-2 text-ink-muted">
        {{ t('tools.shell.server') }}: <bdi dir="ltr">{{ confirmation?.arguments?._execution_target?.server || resultJson.connection_name }}</bdi>
        · {{ t('tools.shell.directory') }}: <bdi dir="ltr">{{ args.arguments?.working_directory }}</bdi>
      </div>
      <pre
        v-if="showArgs || shellPermissions || mandatoryApproval"
        class="max-h-32 overflow-auto rounded bg-gray-50 dark:bg-gray-900 text-chat-2 leading-tight text-gray-600 dark:text-gray-400 p-2 m-0 whitespace-pre-wrap break-words font-mono"
        :dir="isShell ? 'ltr' : undefined"
      >{{ isShell ? args.arguments?.command : confirmationArgs }}</pre>
      <div v-if="shellPermissions && !mandatoryApproval" class="space-y-1 text-chat-2">
        <label class="text-ink-muted">{{ t('tools.remoteShell.pattern') }}</label>
        <UTextarea dir="ltr" :rows="2" v-model="commandPattern" :aria-label="t('tools.remoteShell.pattern')" class="font-mono" />
        <USelect v-model="commandMatch" :options="[{ value: 'exact', label: t('tools.remoteShell.exact') }, { value: 'glob', label: t('tools.remoteShell.glob') }]" />
        <p class="text-ink-muted">{{ t('tools.remoteShell.hint') }}</p>
      </div>
      <div class="flex flex-wrap items-center gap-1.5 text-chat-2">
        <button
          class="px-2 py-0.5 rounded font-medium text-white bg-blue-600 hover:bg-blue-700 transition-colors disabled:opacity-50"
          :disabled="responding" @click="respond(true, false)"
        >{{ t('tools.mcp.allowOnce') }}</button>
        <button
          v-if="showAlwaysAllow"
          data-testid="mcp-always-allow"
          class="px-2 py-0.5 rounded text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 hover:text-gray-700 dark:hover:text-gray-300 transition-colors disabled:opacity-50"
          :disabled="responding" :title="t('tools.mcp.approvalHint')" @click="respond(true, true)"
        >{{ t(shellPermissions ? 'tools.remoteShell.always' : 'tools.mcp.alwaysAllow') }}</button>
        <button
          v-if="!shellPermissions && !mandatoryApproval"
          data-testid="mcp-allow-for-report"
          class="px-2 py-0.5 rounded text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 hover:text-gray-700 dark:hover:text-gray-300 transition-colors disabled:opacity-50"
          :disabled="responding" :title="t('tools.mcp.allowForReportHint')" @click="respond(true, true, 'report')"
        >{{ t('tools.mcp.allowForReport') }}</button>
        <UButton v-if="shellPermissions && !mandatoryApproval && confirmation?.arguments?._execution_target?.session_permissions"
          variant="ghost" size="xs" :disabled="responding" :title="t('tools.remoteShell.sessionHint')" @click="respond(true, true, 'session')">{{ t('tools.remoteShell.session') }}</UButton>
        <span class="h-3 w-px bg-gray-200 dark:bg-gray-700"></span>
        <button
          class="px-2 py-0.5 rounded text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 hover:text-gray-700 dark:hover:text-gray-300 transition-colors disabled:opacity-50"
          :disabled="responding" @click="respond(false, false)"
        >{{ t('tools.mcp.denyOnce') }}</button>
        <button
          v-if="!mandatoryApproval"
          class="px-2 py-0.5 rounded text-ink-muted hover:bg-red-50 dark:hover:bg-red-950 hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50"
          :disabled="responding" :title="t('tools.mcp.approvalHint')" @click="respond(false, true)"
        >{{ t('tools.mcp.alwaysDeny') }}</button>
      </div>
      <div
        v-if="respondError"
        class="flex items-start gap-1 text-chat-2 text-amber-600 dark:text-amber-500"
        data-testid="mcp-approval-error"
      >
        <Icon name="heroicons-exclamation-triangle" class="w-3 h-3 mt-0.5 shrink-0" />
        <span class="break-words">{{ respondError }}</span>
      </div>
    </div>

    <!-- 'ask' policy outcome: who allowed or denied this call. Persisted on
         the tool output, so it survives rehydration; right after a click the
         local decision renders as "by you" until the output arrives. -->
    <div
      v-if="!isShell && isExpanded && approvalOutcome"
      class="mt-1 flex items-center gap-1 text-chat-2"
      :class="approvalOutcome.approved ? 'text-ink-muted' : 'text-amber-600 dark:text-amber-500'"
      data-testid="mcp-approval-outcome"
    >
      <Icon :name="approvalOutcome.approved ? 'heroicons-check-circle' : 'heroicons-no-symbol'" class="w-3 h-3 shrink-0" />
      <span class="truncate">{{ approvalOutcomeLabel }}</span>
    </div>

    <!-- Auto policy verdict ('auto' policy): small-model review outcome -->
    <div
      v-if="!isShell && isExpanded && autoPolicy"
      class="mt-1 flex items-center gap-1 text-chat-2"
      :class="autoPolicy.approved ? 'text-ink-muted' : 'text-amber-600 dark:text-amber-500'"
      data-testid="mcp-auto-policy"
    >
      <Icon :name="autoPolicy.approved ? 'heroicons-shield-check' : 'heroicons-shield-exclamation'" class="w-3 h-3 shrink-0" />
      <span class="truncate" :title="autoPolicyJudge || undefined">{{ autoPolicyLabel }}</span>
    </div>

    <!-- Expandable content -->
    <Transition name="slide">
      <div v-if="!isShell && isExpanded && !isRunning" class="mt-2 space-y-1.5">
        <!-- Command (input) -->
        <div v-if="command" class="group">
          <div
            class="flex items-center text-chat-2 text-gray-500 dark:text-gray-400 cursor-pointer hover:text-gray-600 dark:hover:text-gray-300 mb-0.5"
            @click="showCommand = !showCommand"
          >
            <Icon
              :name="showCommand ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
              class="w-2.5 h-2.5 me-1 text-ink-muted rtl-flip"
            />
            <span>{{ t('tools.common.input') }}</span>
          </div>
          <div v-if="showCommand" class="max-h-28 overflow-auto rounded bg-gray-50 dark:bg-gray-900 border border-gray-100 dark:border-gray-800">
            <pre class="text-chat-2 leading-tight text-gray-600 dark:text-gray-400 p-2 m-0 whitespace-pre-wrap break-words font-mono">{{ command }}</pre>
          </div>
        </div>

        <!-- Result preview -->
        <div v-if="preview" class="group">
          <div
            class="flex items-center text-chat-2 text-gray-500 dark:text-gray-400 cursor-pointer hover:text-gray-600 dark:hover:text-gray-300 mb-0.5"
            @click="showPreview = !showPreview"
          >
            <Icon
              :name="showPreview ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
              class="w-2.5 h-2.5 me-1 text-ink-muted rtl-flip"
            />
            <span>{{ t('tools.common.output') }}</span>
            <span v-if="previewMeta" class="ms-1.5 text-ink-muted">{{ previewMeta }}</span>
          </div>
          <div
            v-if="showPreview"
            class="overflow-auto rounded bg-gray-50 dark:bg-gray-900 border border-gray-100 dark:border-gray-800"
            :class="previewFull ? 'max-h-[32rem]' : 'max-h-56'"
          >
            <pre class="text-chat-2 leading-tight text-gray-600 dark:text-gray-400 p-2 m-0 whitespace-pre-wrap break-words font-mono">{{ preview }}</pre>
          </div>
          <!-- The output now carries the whole result, not three sample rows,
               so a fixed 7rem box scrolls a full response through a slit. -->
          <button
            v-if="showPreview && previewIsLong"
            type="button"
            class="mt-0.5 text-chat-2 text-ink-muted hover:text-gray-600 dark:hover:text-gray-300"
            @click="previewFull = !previewFull"
          >{{ previewFull ? t('tools.common.collapse') : t('tools.common.expand') }}</button>
        </div>

        <!-- Error message (amber: a failed tool call is recoverable context) -->
        <div v-if="errorMessage" class="text-chat-2 text-amber-600 dark:text-amber-500 bg-amber-50/60 dark:bg-amber-950/40 rounded px-2 py-1">
          {{ errorMessage }}
        </div>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { computed, inject, ref, watch } from 'vue'
import RemoteShellTool from '~/components/tools/RemoteShellTool.vue'
import { isToolRunning, toolOutcome } from '~/utils/toolOutcome'
import { canAlwaysAllow } from '~/utils/toolPolicies'
import { useToolConnectionIcon } from '~/composables/useToolConnectionIcon'
import McpAppFrame from '~/components/tools/McpAppFrame.vue'
const { t } = useResponseI18n()

interface ToolExecution {
  id: string
  tool_name: string
  tool_action?: string
  status: string
  result_summary?: string
  result_json?: any
  arguments_json?: any
  duration_ms?: number
}

const props = defineProps<{
  toolExecution: ToolExecution
  dataSources?: any[]
  systemCompletionId?: string | null
  runStatus?: string
}>()

const isExpanded = ref(false)
const showPreview = ref(true)
const showCommand = ref(true)

const status = computed(() => props.toolExecution?.status || '')
// Live stream says 'running'; a row loaded after reload says 'in_progress'.
// Both mean the tool has not finished — without this, a reloaded tool that
// is waiting for approval drew a finished-looking header until the next
// keepalive flipped it to 'running'.
const isRunning = computed(() => isToolRunning(status.value))

// ── 'ask' policy: mid-run approval card ─────────────────────────────
const confirmation = computed(() => (props.toolExecution as any).confirmation || null)
const shellPermissions = computed(() => !!confirmation.value?.arguments?._execution_target?.shell_permissions)
const commandPattern = ref('')
const commandMatch = ref('exact')
watch(() => confirmation.value?.confirmation_id, () => {
  commandPattern.value = confirmation.value?.arguments?.command || ''
  commandMatch.value = 'exact'
}, { immediate: true })
const mandatoryApproval = computed(() => !!confirmation.value?.arguments?._execution_target?.mandatory_approval)
const progressStage = computed(() => (props.toolExecution as any).progress_stage || '')
const answered = ref(false)
const responding = ref(false)

const showApprovalCard = computed(() =>
  !!confirmation.value?.confirmation_id &&
  !answered.value &&
  isRunning.value &&
  ['awaiting_confirmation', 'awaiting_approval'].includes(progressStage.value)
)

// The clicker's own decision, kept so the outcome shows instantly ("by you")
// while the run resumes and before the persisted output arrives.
const localDecision = ref<{ approved: boolean } | null>(null)

// Persisted 'ask' outcome from the tool output (survives rehydration), with
// the local click as fallback. A timed-out approval is not a decision.
const approvalOutcome = computed(() => {
  const a = (resultJson.value as any).approval
  if (a && !a.timed_out && !a.cancelled) return { approved: !!a.approved, name: a.resolved_by_name || '' }
  if (localDecision.value) return { approved: localDecision.value.approved, name: '' }
  return null
})

const approvalOutcomeLabel = computed(() => {
  const o = approvalOutcome.value
  if (!o) return ''
  if (o.name) return o.approved ? t('tools.mcp.allowedBy', { name: o.name }) : t('tools.mcp.deniedBy', { name: o.name })
  return o.approved ? t('tools.mcp.allowedByYou') : t('tools.mcp.deniedByYou')
})

// Card-only context (the agent the call goes through, a preview and the
// effect) arrives in `confirmation.display`, apart from the arguments: the
// card always shows every argument the tool will receive.
const display = computed(() => (confirmation.value?.display || {}) as Record<string, any>)
const actionPreview = computed(() => String(display.value.preview || ''))
const actionEffect = computed(() => {
  const e = display.value.effect
  return ['read', 'modify', 'external', 'destructive'].includes(e) ? e : ''
})
const viaAgentName = computed(() => display.value.via_agent?.name || '')

// "Always allow" is a lasting choice, so it is offered only where 'allow' is a
// policy this user may pick for the tool (`display.allowed_policies`, from the
// backend's rule set). A card from a server that does not send the list keeps
// the rule the card had: not for a destructive effect or a locked policy.
const showAlwaysAllow = computed(() => !mandatoryApproval.value && canAlwaysAllow(
  display.value.allowed_policies,
  actionEffect.value !== 'destructive' && !display.value.locked,
))

// The automatic review ("Auto") looked at this call and passed it to a person.
const review = computed(() => {
  const r = display.value.review
  return r && typeof r === 'object' ? r as Record<string, any> : null
})
const reviewLimitedBy = computed(() => String(review.value?.limited_by_effect || ''))
const reviewNote = computed(() => {
  if (!review.value) return ''
  if (reviewLimitedBy.value === 'destructive') return t('tools.mcp.review.destructive')
  const reason = String(review.value.reason || '').trim()
  return reason ? t('tools.mcp.review.passedReason', { reason }) : t('tools.mcp.review.passed')
})
const unconfirmedRepeat = computed(() => display.value.unconfirmed_repeat === true)

const confirmationArgs = computed(() => {
  const a = confirmation.value?.arguments
  if (!a || !Object.keys(a).length) return ''
  try { return JSON.stringify(a, null, 2) } catch { return String(a) }
})

// Compact one-line call echo, e.g. create_item({"board_id": 1, …}); click to expand.
const showArgs = ref(false)
const argsOneLine = computed(() => {
  if (!confirmation.value) return ''
  const name = confirmation.value.tool_name || 'tool'
  const a = confirmation.value.arguments
  if (!a || !Object.keys(a).length) return `${name}()`
  try { return `${name}(${JSON.stringify(a)})` } catch { return `${name}(…)` }
})

// A failed response must be visible: silently swallowing it made the buttons
// look dead while the run waited out its approval timeout.
const respondError = ref('')

const { markConfirmationAnswered } = useToolConfirmations()

// scope: how far the answer reaches — 'always' (saved for this tool), 'report'
// (this report only), or the shell card's 'session' (= this report).
async function respond(approved: boolean, remember: boolean, scope = 'always') {
  if (!confirmation.value?.confirmation_id || !props.systemCompletionId || responding.value) return
  responding.value = true
  respondError.value = ''
  try {
    const res = await useMyFetch(
      `/completions/${props.systemCompletionId}/mcp_tool_confirmations/${confirmation.value.confirmation_id}`,
      { method: 'POST', body: { approved, remember, permission_scope: remember ? scope : 'once', ...(shellPermissions.value ? { command_pattern: commandPattern.value, command_match: commandMatch.value } : {}) } }
    )
    if (res?.error?.value) {
      const err = res.error.value as any
      console.warn('Failed to respond to tool approval', err)
      respondError.value = err?.statusCode === 410
        ? t('tools.mcp.approvalExpired')
        : t('tools.mcp.approvalFailed')
    } else {
      answered.value = true
      markConfirmationAnswered(confirmation.value?.confirmation_id)
      localDecision.value = { approved }
    }
  } catch (e) {
    console.warn('Failed to respond to tool approval', e)
    respondError.value = t('tools.mcp.approvalFailed')
  } finally {
    responding.value = false
  }
}

// ── 'auto' policy: small-model review verdict ──────────────────────
// Live runs carry it on the tool_execution (SSE handler); rehydrated runs
// read the persisted copy from result_json.
const autoPolicy = computed(() => {
  const live = (props.toolExecution as any).auto_policy
  if (live) return live
  const rj = resultJson.value as any
  if (rj.policy_verdict) return rj.policy_verdict
  if (rj.blocked_by_policy === 'auto') {
    return { approved: false, reason: rj.policy_reason || '' }
  }
  if (rj.blocked_by_policy === 'blocklist') {
    return { approved: false, reason: rj.policy_reason || '', decided_by: 'rule:blocklist' }
  }
  if (rj.blocked_by_policy === 'unattended') {
    return { approved: false, reason: '', decided_by: 'unattended_setting' }
  }
  if (rj.blocked_by_policy === 'unknown_tool') {
    return { approved: false, reason: '', decided_by: 'rule:unknown_tool' }
  }
  return null
})

// Decisions made by a rule or the permission mode get their own wording; a
// judge's verdict keeps its reason.
const DECIDED_BY_KEYS: Record<string, string> = {
  'mode:allow_all': 'allowAll',
  'rule:read_only': 'readOnly',
  'rule:blocklist': 'blocklist',
  'remembered:report': 'rememberedReport',
  'unattended_setting': 'unattended',
  'rule:unknown_tool': 'unknownTool',
}
const autoPolicyLabel = computed(() => {
  const p = autoPolicy.value as any
  if (!p) return ''
  const key = p.decided_by && DECIDED_BY_KEYS[p.decided_by]
  if (key) {
    const base = t(`tools.mcp.decidedBy.${key}.${p.approved ? 'allowed' : 'refused'}`)
    return key === 'blocklist' && p.reason ? `${base} — ${p.reason}` : base
  }
  const base = p.approved ? t('tools.mcp.autoApproved') : t('tools.mcp.autoDenied')
  return p.reason ? `${base} — ${p.reason}` : base
})
// Which model reviewed the call, when the verdict names it.
const autoPolicyJudge = computed(() => {
  const model = (autoPolicy.value as any)?.judge_model
  return typeof model === 'string' && model ? t('tools.mcp.review.judgeModel', { model }) : ''
})
// The raw name: execute_mcp after the server's rewrite, but a native
// mcp__<connection>__<tool> or call_tool while it streams. All three render
// as execute_mcp, with the arguments mapped to its shape.
const rawToolName = computed(() => props.toolExecution?.tool_name || '')
const toolName = computed(() => {
  const n = rawToolName.value
  if (n.startsWith('mcp__') || n === 'call_tool') return 'execute_mcp'
  if (n === 'search_tools') return 'search_mcps'
  return n
})
const nativeToolPart = (name: string) => {
  const parts = (name || '').split('__')
  return parts.length >= 3 ? parts.slice(2).join('__') : name
}
const args = computed(() => {
  const a = (props.toolExecution?.arguments_json || {}) as any
  const n = rawToolName.value
  if (n.startsWith('mcp__')) return { tool_name: nativeToolPart(n), arguments: a }
  if (n === 'call_tool') return { tool_name: nativeToolPart(a.name || ''), arguments: a.arguments || {}, title: a.title }
  return a
})
const resultJson = computed(() => props.toolExecution?.result_json || {})
// Set by execute_mcp when the tool renders into an MCP App (ui:// resource).
// Only the signed-in report page hosts apps (it provides 'mcpAppHost'); a
// public conversation shows the tool's text result.
const appHost = inject('mcpAppHost', null)
const mcpApp = computed(() => {
  const app = (resultJson.value as any).mcp_app
  return app && typeof app === 'object' && app.resource_uri ? app : null
})

const isExecuteMcp = computed(() => toolName.value === 'execute_mcp')

// The MCP/API connection this row is about — resolved from the report's data
// sources via the shared resolver (handles execute_mcp's connection_name /
// connection_id, search_mcps' connection_ids, and a sole-provider fallback so
// "Finding <provider> tools" discovery rows get the brand icon too).
const mcpConnIcon = useToolConnectionIcon(
  () => ({ ...props.toolExecution, arguments_json: args.value }),
  () => props.dataSources,
  { connectionTypes: ['mcp', 'custom_api', 'remote_ssh', 'remote_smb'] },
)

// Catalog key ("monday", "notion", …) so known connectors get their brand
// icon; custom MCP servers have none and fall back to the MCP logo.
const connectionIcon = computed(() => resultJson.value.connection_type
  ? { type: resultJson.value.connection_type, connectorKey: mcpConnIcon.value?.connectorKey || null }
  : mcpConnIcon.value)
const isShell = computed(() => args.value.tool_name === 'execute_shell' && (
  connectionIcon.value?.type === 'remote_ssh' || shellPermissions.value
))

// Read-only operations of a remote-server (SSH/SMB) connection. They run
// through execute_mcp like any MCP tool, but read like file reads: "Read
// app.log · web-01", not "read_file · web-01" under a terminal icon. The
// terminal glyph stays reserved for execute_shell (RemoteShellTool).
const REMOTE_OPS = ['read_file', 'list_directory', 'search_file', 'system_status'] as const
type RemoteOp = typeof REMOTE_OPS[number]
const REMOTE_OP_ICONS: Record<RemoteOp, string> = {
  read_file: 'heroicons-document-text',
  list_directory: 'heroicons-folder-open',
  search_file: 'heroicons-document-magnifying-glass',
  system_status: 'heroicons-server',
}
const remoteOp = computed<RemoteOp | null>(() => {
  const type = resultJson.value.connection_type || connectionIcon.value?.type
  if (type !== 'remote_ssh' && type !== 'remote_smb') return null
  const name = args.value.tool_name
  return (REMOTE_OPS as readonly string[]).includes(name) ? name as RemoteOp : null
})
const remoteOpIcon = computed(() => remoteOp.value ? REMOTE_OP_ICONS[remoteOp.value] : '')
const remoteOpPath = computed<string>(() => {
  const p = args.value.arguments?.path
  return remoteOp.value && typeof p === 'string' ? p : ''
})
// Basename of a POSIX, Windows or share-relative path; a bare root keeps its
// full form so "/" or "C:\\" still says something.
function pathTail(p: string): string {
  const trimmed = p.replace(/[\\/]+$/, '')
  const tail = trimmed.split(/[\\/]/).pop()
  return tail || p
}
// File, search text and server are LTR fragments inside a possibly RTL
// sentence; first-strong isolates keep "קורא את app.log…" from reordering.
const isolate = (v: string) => `\u2068${v}\u2069`
const remoteOpLabel = (phase: 'running' | 'done') => {
  const op = remoteOp.value
  if (!op) return ''
  const a = args.value.arguments || {}
  const base = t(`tools.remoteOp.${op}.${phase}`, {
    name: isolate(pathTail(remoteOpPath.value) || '…'),
    text: isolate(typeof a.text === 'string' ? a.text : ''),
  })
  const server = resultJson.value.execution_target?.server || resultJson.value.connection_name
  return server ? `${base} · ${isolate(server)}` : base
}

const { durationMs } = useFormatDuration(useResponseI18n().locale)
const duration = computed(() => durationMs(props.toolExecution?.duration_ms || null))

// Model-authored, human-readable label for this call (e.g. "Searching Notion
// for churned customers"). When present it replaces the mechanical
// connection/tool-name label in the header — the brand icon still renders.
const modelTitle = computed<string>(() => {
  const tt = args.value?.title
  return typeof tt === 'string' && tt.trim() ? tt.trim() : ''
})

const runningLabel = computed(() => {
  // Only ask for approval when the card is on screen to give it. The keepalive
  // sets the stage on its own; without the card the header asked the user for
  // a decision there was no button to make, so fall through to "Calling …".
  if (toolName.value === 'execute_mcp' && showApprovalCard.value) {
    const label = t('tools.mcp.awaitingApproval', { name: args.value.tool_name || confirmation.value?.tool_name || 'tool' })
    const conn = confirmation.value?.connection_name
    return conn ? `${label} · ${conn}` : label
  }
  if (toolName.value === 'execute_mcp' && progressStage.value === 'auto_policy_review') {
    return t('tools.mcp.autoReviewing', { name: args.value.tool_name || 'tool' })
  }
  if (modelTitle.value) return modelTitle.value
  if (remoteOp.value) return remoteOpLabel('running')
  // search_tools also finds built-in tools (<more_tools>), not only MCP ones.
  if (rawToolName.value === 'search_tools') return t('tools.mcp.searchingTools')
  if (toolName.value === 'search_mcps') return t('tools.mcp.searching')
  if (toolName.value === 'execute_mcp') {
    const label = args.value.tool_name || resultJson.value.connection_name || 'MCP tool'
    return t('tools.mcp.callingTool', { name: label })
  }
  if (toolName.value === 'write_csv') return t('tools.mcp.writingCsv')
  return t('tools.mcp.running')
})

// A failure with a known cause (`failure_kind`) says what it is and what
// fixes it, instead of "(failed)". Empty for an ordinary failure, and for a
// refusal the existing policy labels already describe.
const failureKind = computed<string>(() => {
  const rj = resultJson.value as any
  if (!isExecuteMcp.value || rj.success !== false) return ''
  return rj.failure_kind
    || (rj.blocked_by_policy === 'org_mcp_disabled' ? 'feature_disabled' : '')
    || (rj.outcome === 'delivery_unknown' ? 'delivery_unknown' : '')
})
const failureLine = computed(() => {
  const rj = resultJson.value as any
  const kind = failureKind.value
  if (!kind) return ''
  const name = args.value.tool_name || rj.connection_name || 'MCP tool'
  const key = (suffix: string) => `tools.mcp.failure.${suffix}`
  switch (kind) {
    case 'missing_scopes': {
      const scopes = Array.isArray(rj.missing_scopes) ? rj.missing_scopes.filter((s: any) => typeof s === 'string' && s) : []
      return scopes.length
        ? t(key('missing_scopes'), { name, scopes: isolate(scopes.join(', ')) })
        : t(key('missing_scopes_unnamed'), { name })
    }
    case 'sign_in_required':
    case 'connection_unavailable':
    case 'approval_unavailable':
    case 'delivery_unknown':
      return t(key(kind), { name })
    case 'tool_disabled':
      return t(key(rj.disabled_at === 'connection' ? 'tool_disabled_connection'
        : rj.disabled_at === 'agent' ? 'tool_disabled_agent' : 'tool_disabled'), { name })
    case 'feature_disabled':
      return t(key('feature_disabled'))
    case 'policy_denied':
      if (rj.denied_by === 'user') return t(key('policy_denied_user'), { name })
      if (rj.denied_by === 'admin') return t(key('policy_denied_admin'), { name })
      return ''
    default:
      return ''
  }
})
const doneLabel = computed(() => {
  if (toolName.value === 'search_mcps') {
    // Prefer the model's label but keep the useful result count suffix.
    if (modelTitle.value) {
      const count = resultJson.value.total_count ?? resultJson.value.tools?.length
      return count != null ? `${modelTitle.value} (${count})` : modelTitle.value
    }
    const count = resultJson.value.total_count ?? resultJson.value.tools?.length ?? 0
    return t('tools.mcp.foundTools', { count })
  }
  if (toolName.value === 'execute_mcp') {
    // On failure always surface the failed state; otherwise prefer the label.
    if (resultJson.value.success === false) {
      if (failureLine.value) return failureLine.value
      const connName = resultJson.value.connection_name || args.value.tool_name || 'MCP tool'
      const blocked = resultJson.value.blocked_by_policy
      if (blocked === 'ask') return `${args.value.tool_name || connName} · ${t(`tools.shell.${toolOutcome(resultJson.value, status.value, progressStage.value, props.runStatus)}`)}`
      if (blocked === 'auto') return t('tools.mcp.autoDeclinedLabel', { name: args.value.tool_name || connName })
      if (blocked) return t('tools.mcp.blockedByPolicy', { name: args.value.tool_name || connName })
      return t('tools.mcp.failed', { name: connName })
    }
    if (modelTitle.value) return modelTitle.value
    if (remoteOp.value) return remoteOpLabel('done')
    // The tool that ran, with its connection: "find_artist · music-store".
    const called = args.value.tool_name
    const connName = resultJson.value.connection_name
    return [called, connName].filter(Boolean).join(' · ') || 'MCP tool'
  }
  if (modelTitle.value) return modelTitle.value
  if (toolName.value === 'write_csv') {
    const rows = resultJson.value.row_count
    return rows ? t('tools.common.rows', { n: rows }) : 'CSV'
  }
  return 'MCP tool'
})

// The actual call being made — surfaced so users can see WHAT was invoked,
// not just the result. execute_mcp: the underlying tool + its arguments.
// search_mcps / write_csv: the relevant query/code input.
const command = computed(() => {
  const a = args.value || {}
  if (toolName.value === 'execute_mcp') {
    const called = a.tool_name
    if (!called) return ''
    const toolArgs = a.arguments
    if (toolArgs && Object.keys(toolArgs).length) {
      return `${called}(${JSON.stringify(toolArgs, null, 2)})`
    }
    return `${called}()`
  }
  if (toolName.value === 'search_mcps') {
    return a.query ? `query: ${a.query}` : ''
  }
  if (toolName.value === 'write_csv') {
    return a.code || ''
  }
  return ''
})

// A found tool's first sentence: built-in descriptions run to pages, and the
// list is there to show WHICH tools matched, not how to use them.
const oneLine = (text: string) => {
  const flat = String(text || '').replace(/\s+/g, ' ').trim().replace(/^(ACTION|RESEARCH|READ|WRITE)\s*:\s*/, '')
  const first = flat.split(/(?<=[.!?])\s/)[0] || flat
  return first.length > 140 ? `${first.slice(0, 139).trimEnd()}…` : first
}

const preview = computed(() => {
  const rj = resultJson.value
  // search_mcps: show tool list
  if (toolName.value === 'search_mcps' && Array.isArray(rj.tools)) {
    return rj.tools.map((t: any) => `${t.name} — ${oneLine(t.description)}`).join('\n')
  }
  // execute_mcp: show preview data
  if (rj.preview) {
    return typeof rj.preview === 'string' ? rj.preview : JSON.stringify(rj.preview, null, 2)
  }
  // write_csv: show execution log
  if (rj.execution_log) return rj.execution_log
  // fallback
  if (rj.details) return rj.details
  return ''
})

const previewFull = ref(false)
const previewIsLong = computed(() => (preview.value?.split('\n').length || 0) > 14)

// "12 of 486 records" — the counts live on the output; showing them here is
// what tells a reader the panel holds a slice rather than the whole response.
const previewMeta = computed(() => {
  const rj = resultJson.value
  if (!isExecuteMcp.value) return ''
  const total = rj.row_count
  if (total == null) return ''
  if (rj.preview_truncated && rj.preview_row_count != null) {
    return t('tools.mcp.recordsPartial', { shown: rj.preview_row_count, total })
  }
  return t('tools.mcp.records', { n: total })
})

const errorMessage = computed(() => resultJson.value.blocked_by_policy === 'ask' && resultJson.value.approval
  ? t(`tools.shell.${toolOutcome(resultJson.value, status.value, progressStage.value, props.runStatus)}`)
  : resultJson.value.error_message || resultJson.value.error || '')

function toggleExpanded() {
  isExpanded.value = !isExpanded.value
}
</script>

<style scoped>
.fade-enter-active, .fade-leave-active {
  transition: opacity 0.2s ease;
}
.fade-enter-from, .fade-leave-to {
  opacity: 0;
}

.slide-enter-active, .slide-leave-active {
  transition: all 0.15s ease;
  overflow: hidden;
}
.slide-enter-from, .slide-leave-to {
  opacity: 0;
  max-height: 0;
}
.slide-enter-to, .slide-leave-from {
  opacity: 1;
  max-height: 300px;
}
</style>
