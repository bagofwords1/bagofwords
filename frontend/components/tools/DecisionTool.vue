<template>
  <!-- A choice a decision model made before one of the agent's steps
       (backend app/ai/prehook.py). Same one-line shape as every tool step. -->
  <div v-if="shown" class="min-w-0" :data-testid="`decision-${decision}`">
    <ToolCallHeader :tool-execution="toolExecution" :icon="icon" :expanded="expanded" @toggle="expanded = !expanded">
      <template #label>{{ label }}<template v-if="subject">{{ ' ' }}<span class="font-medium">{{ subject }}</span></template></template>
    </ToolCallHeader>
    <!-- The trace says who answered without a click. In the conversation it
         stays with the rest of the detail. -->
    <div v-if="showUnchanged && answeredBy" class="ms-1 mt-0.5 text-chat-3 text-ink-muted" data-testid="decision-answered-by">
      {{ answeredBy }}
      <div v-for="note in fallbackNotes" :key="note" class="text-amber-700 dark:text-amber-400" data-testid="decision-fallback">{{ note }}</div>
    </div>
    <div v-show="expanded" class="tool-call-details min-w-0 mt-2 ms-1 space-y-1 text-chat-3 text-ink-muted">
      <ul v-if="rows.length" class="space-y-0.5">
        <li v-for="(row, i) in rows" :key="i" class="flex items-baseline gap-2 min-w-0">
          <span v-if="hasScores" class="w-10 flex-shrink-0 text-end font-mono tabular-nums">{{ row.pct }}</span>
          <span class="truncate" :class="{ 'text-ink-2': row.strong }">{{ row.text }}</span>
          <span v-if="row.tag" class="flex-shrink-0 px-1 rounded-sm bg-surface-muted">{{ row.tag }}</span>
          <span v-if="row.model" class="ms-auto flex-shrink-0" dir="ltr" data-testid="decision-row-model">{{ row.model }}</span>
        </li>
      </ul>
      <div v-if="meta" data-testid="decision-meta">{{ meta }}</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, provide, ref } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { isDecisionShown } from '~/utils/decisionStep'
import { toolAgentIconKey } from '~/utils/toolAgentIcon'
import { useResponseI18n } from '~/composables/useResponseI18n'

const { t, locale: responseLocale } = useResponseI18n()
const { durationMs } = useFormatDuration(responseLocale)

const props = defineProps<{
  toolExecution: {
    id?: string
    tool_name?: string
    tool_action?: string
    status: string
    result_summary?: string
    result_json?: any
  }
  // The trace: the full record, with who answered and every check asked. The
  // conversation shows every built-in decision, including one that changed
  // nothing, but of what the organization wrote only what matched.
  showUnchanged?: boolean
}>()

// A decision is the run's own, never an agent's: without this the row shows
// the generic agent icon in place of its own.
provide(toolAgentIconKey, computed(() => undefined))

const expanded = ref(false)
const rj = computed<any>(() => props.toolExecution?.result_json || {})
const decision = computed<string>(() => rj.value.decision || props.toolExecution?.tool_action || '')
const running = computed(() => ['running', 'in_progress', 'pending', 'queued'].includes(props.toolExecution?.status || ''))
const changed = computed<boolean>(() => !!rj.value.changed)
const shown = computed(() => running.value || !!props.showUnchanged || isDecisionShown({ ...props.toolExecution, tool_name: 'decision' }))

const icon = computed(() => {
  if (decision.value === 'pick_agents') return 'heroicons-user-group'
  // Both ways the context is cleaned: earlier results and instructions.
  if (decision.value === 'trim_context' || decision.value === 'clear_instructions') return 'heroicons-scissors'
  if (decision.value === 'saved_query') return 'heroicons-bookmark'
  if (decision.value === 'pick_instructions') return 'heroicons-book-open'
  if (decision.value === 'guard') return rj.value.stopped ? 'heroicons-hand-raised' : 'heroicons-check-circle'
  if (decision.value === 'custom') return rj.value.stopped ? 'heroicons-hand-raised' : 'heroicons-shield-check'
  return 'heroicons-bolt'
})

const pct = (p: any): string => (typeof p === 'number' ? `${Math.round(p * 100)}%` : '')

const label = computed<string>(() => {
  if (running.value) return t('tools.decision.deciding')
  const r = rj.value
  if (decision.value === 'pick_agents') {
    if (changed.value && r.added) return t('tools.decision.addedAgents')
    if (changed.value) return t('tools.decision.focusedOn')
    return r.hook === 'step' ? t('tools.decision.noMoreAgents') : t('tools.decision.keptAgents')
  }
  if (decision.value === 'guard') {
    return r.stopped ? t('tools.decision.guardStopped') : t('tools.decision.guardContinues')
  }
  if (decision.value === 'custom') {
    if (r.stopped) return t('tools.decision.customBlocked')
    return customYes.value.length ? t('tools.decision.customMatched') : t('tools.decision.customNone')
  }
  if (decision.value === 'trim_context') {
    const total = Array.isArray(r.items) ? r.items.length : (r.hidden || 0) + (r.summarized || 0) + (r.kept || 0)
    const vars = { hidden: r.hidden || 0, summarized: r.summarized || 0, total }
    if (r.hidden && r.summarized) return t('tools.decision.hidAndSummarized', vars)
    if (r.hidden) return t('tools.decision.hid', vars)
    if (r.summarized) return t('tools.decision.summarized', vars)
    return t('tools.decision.keptResults', vars)
  }
  if (decision.value === 'saved_query') {
    return changed.value ? t('tools.decision.matchedSavedQuery') : t('tools.decision.noSavedQuery')
  }
  if (decision.value === 'pick_instructions') {
    return changed.value ? t('tools.decision.loadedInstructions') : t('tools.decision.noInstructions')
  }
  if (decision.value === 'clear_instructions') {
    return changed.value ? t('tools.decision.clearedInstructions') : t('tools.decision.instructionsStillApply')
  }
  return props.toolExecution?.result_summary || t('tools.decision.deciding')
})

// The thing that was chosen, set in a heavier weight after the verb.
const subject = computed<string>(() => {
  if (running.value) return ''
  if (decision.value === 'custom') return customYes.value.map((c: any) => c.question).join('; ')
  if (!changed.value) return ''
  const r = rj.value
  if (['pick_agents', 'pick_instructions', 'clear_instructions'].includes(decision.value)) {
    return (r.picked || []).map((p: any) => p.name).filter(Boolean).join(', ')
  }
  if (decision.value === 'saved_query') return r.picked?.name || ''
  return ''
})

// Custom decisions: one step per hook, every check with its answer.
// The conversation is given only the matched checks someone chose to show,
// without scores (see backend app/core/decision_visibility.py); the trace of
// someone who writes the rules has every check with its probability.
const customYes = computed<any[]>(() =>
  (decision.value === 'custom' ? (rj.value.checks || []).filter((c: any) => c.yes !== false) : []))

// The guard has one line of detail: the condition and how sure the model is.
const guardRow = computed<Row[]>(() => (
  decision.value === 'guard' && rj.value.condition
    ? [{ pct: pct(rj.value.probability), text: String(rj.value.condition), strong: !rj.value.stopped }]
    : []
))

// Who answered (full record only). Built-in decisions run on one decision
// model. An organization's own checks may each name a model, and fall back to
// the run's chat model; `answerers` lists them. Older records have only a name
// per check: `decision_model` on those is the run's, which may have answered
// none of them.
interface Answerer { name: string; kind?: string; fallback?: string }
const answerers = computed<Answerer[]>(() => {
  const r = rj.value
  if (Array.isArray(r.answerers)) return r.answerers
  if (decision.value === 'custom') {
    const names: string[] = (r.checks || []).map((c: any) => c.answered_by).filter(Boolean)
    return [...new Set(names)].map(name => ({ name }))
  }
  return r.decision_model ? [{ name: String(r.decision_model), kind: 'decision' }] : []
})
const answeredBy = computed<string>(() => {
  if (running.value || !answerers.value.length) return ''
  const models = answerers.value.map((a) => {
    const kind = a.kind === 'chat' ? t('tools.decision.chatModel') : a.kind === 'decision' ? t('tools.decision.decisionModel') : ''
    return kind ? `${a.name} (${kind})` : a.name
  })
  const latency = rj.value.latency_ms
  return [
    t('tools.decision.answeredBy', { models: models.join(', ') }),
    typeof latency === 'number' && latency > 0 ? durationMs(latency) : '',
  ].filter(Boolean).join(' · ')
})
const fallbackNotes = computed<string[]>(() => [...new Set(answerers.value.filter(a => a.fallback).map(a =>
  t(a.fallback === 'model_unavailable' ? 'tools.decision.fallbackUnavailable' : 'tools.decision.fallbackNoDecisionModel', { model: a.name })))])

interface Row { pct: string; text: string; strong?: boolean; tag?: string; model?: string }

const rows = computed<Row[]>(() => {
  const r = rj.value
  if (decision.value === 'guard') return guardRow.value
  if (decision.value === 'custom') {
    return (r.checks || []).slice(0, 20).map((c: any) => ({
      pct: pct(c.probability),
      text: c.question || '',
      strong: c.yes !== false,
      tag: c.yes === false ? undefined
        : [t(`tools.decision.customAction.${c.action}`), c.target,
            c.cleaned ? t('tools.decision.customCleaned', { count: c.cleaned }) : '', c.applied === false ? t('tools.decision.customSkipped') : '']
            .filter(Boolean).join(' · '),
      // One model for all of them is already named above.
      model: answerers.value.length > 1 ? c.answered_by : undefined,
    }))
  }
  if (decision.value === 'trim_context') {
    return (r.items || []).slice(0, 12).map((it: any) => ({
      // Cleaned because the user asked: its score did not decide.
      pct: it.user_asked ? '' : pct(it.probability),
      text: it.title || it.tool || '',
      strong: it.level === 'full',
      tag: it.user_asked ? t('tools.decision.levelAsked')
        : it.by_rule ? t('tools.decision.levelRule')
        : it.level === 'hidden' ? t('tools.decision.levelHidden')
        : it.level === 'summary' ? t('tools.decision.levelSummary') : t('tools.decision.levelFull'),
    }))
  }
  if (decision.value === 'clear_instructions') {
    // What stayed is the strong row: the opposite of a pick.
    const cleared = new Set((r.picked || []).map((p: any) => p.name))
    // The conversation gets no scores: it lists what was cleared.
    const asked = r.options || (r.picked || []).map((p: any) => ({ value: p.name }))
    return asked.slice(0, 12).map((o: any) => ({
      pct: pct(o.probability),
      text: String(o.value ?? ''),
      strong: !cleared.has(o.value),
      tag: cleared.has(o.value) ? t('tools.decision.levelCleared') : t('tools.decision.levelFull'),
    }))
  }
  const pickedNames = new Set<string>(
    (decision.value === 'pick_agents' || decision.value === 'pick_instructions')
      ? (changed.value ? (r.picked || []).map((p: any) => p.name) : [])
      : (changed.value && r.picked?.name ? [r.picked.name] : []),
  )
  return (r.options || []).slice(0, 8).map((o: any) => ({
    pct: pct(o.probability),
    text: String(o.value ?? ''),
    strong: pickedNames.has(String(o.value ?? '')),
  }))
})

// Scores are only in the full record; without them the column is dropped.
const hasScores = computed(() => rows.value.some(r => !!r.pct))

const meta = computed<string>(() => {
  const r = rj.value
  const parts: string[] = []
  if (typeof r.stop_below === 'number') parts.push(t('tools.decision.stopsBelow', { pct: Math.round(r.stop_below * 100) }))
  if (typeof r.threshold === 'number') parts.push(t('tools.decision.needs', { pct: Math.round(r.threshold * 100) }))
  if (typeof r.clear_below === 'number') parts.push(t('tools.decision.clearsBelow', { pct: Math.round(r.clear_below * 100) }))
  if (typeof r.check === 'number') parts.push(t('tools.decision.check', { pct: Math.round(r.check * 100) }))
  if (r.tokens_saved) parts.push(t('tools.decision.tokensSaved', { count: Number(r.tokens_saved).toLocaleString() }))
  if (!props.showUnchanged && answeredBy.value) parts.push(answeredBy.value)
  return parts.join(' · ')
})
</script>
