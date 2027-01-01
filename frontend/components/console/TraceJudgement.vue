<template>
    <!-- What the judge made of one answer: each problem with the reason, the
         quote it points at and how to fix it; then the checks that passed. -->
    <section class="mt-4" data-testid="trace-judgement">
        <div class="flex items-center gap-2 mb-2">
            <div class="text-2xs uppercase tracking-wide text-ink-muted">{{ $t('judge.title') }}</div>
            <JudgePill :judgement="judgement" />
        </div>

        <p v-if="judgement.withheld" class="mb-2 flex items-center gap-1 text-xs text-ink-muted" data-testid="judge-withheld">
            <UIcon name="i-heroicons-lock-closed" class="w-3 h-3" />{{ $t('judge.withheld') }}
        </p>

        <div v-if="judgement.status === 'not_scored'" class="rounded-md border border-line px-3 py-2.5 text-xs" data-testid="judge-not-scored">
            <div class="font-medium text-ink">{{ reasonText }}</div>
            <p class="mt-0.5 text-ink-muted">{{ reasonHint }}</p>
        </div>

        <div class="space-y-2">
            <article
                v-for="(c, i) in shown"
                :key="c.key + i"
                class="rounded-md border border-line px-3 py-2.5 text-xs"
                :data-testid="`judge-problem-${c.issue}`"
            >
                <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <UIcon
                        :name="!isLive(c) ? 'i-heroicons-question-mark-circle' : 'i-heroicons-exclamation-triangle'"
                        class="w-4 h-4 shrink-0"
                        :class="!isLive(c) ? 'text-ink-muted' : 'text-red-600 dark:text-red-400'"
                    />
                    <span class="font-medium text-ink">{{ issueLabel(c.issue!, t, te) }}</span>
                    <UTooltip v-if="sure(c)" :text="$t('judge.sureHint')">
                        <span class="tabular-nums text-ink-muted">{{ sure(c) }}</span>
                    </UTooltip>
                    <span :class="[PILL, verdictTone(c)]" class="ms-auto">{{ verdictText(c) }}</span>
                </div>
                <p v-if="c.source !== 'builtin' && c.question" v-text-dir.align class="text-start mt-1.5 text-ink-muted">{{ c.question }}</p>
                <p v-if="c.why" v-text-dir.align class="text-start mt-1.5 text-ink-2 leading-relaxed">{{ c.why }}</p>
                <blockquote v-if="c.quote" v-text-dir.align class="text-start mt-1.5 border-s-2 border-line-strong ps-2 font-mono text-2xs text-ink-2 whitespace-pre-wrap break-words" data-testid="judge-quote">{{ c.quote }}</blockquote>
                <dl v-if="c.verdict !== 'rejected' && (c.cause || c.suggested_fix)" class="mt-2 grid grid-cols-[max-content,1fr] gap-x-3 gap-y-1">
                    <template v-if="c.cause">
                        <dt class="text-ink-muted">{{ $t('judge.cause') }}</dt>
                        <dd class="text-ink">{{ causeLabel(c.cause, t, te) }}</dd>
                    </template>
                    <template v-if="c.suggested_fix">
                        <dt class="text-ink-muted">{{ $t('judge.fix') }}</dt>
                        <dd v-text-dir.align class="text-start text-ink">{{ c.suggested_fix }}</dd>
                    </template>
                </dl>
                <button
                    v-if="c.tool_execution_id && stepOf(c.tool_execution_id)"
                    type="button"
                    class="mt-2 me-4 inline-flex items-center gap-1 font-medium text-blue-700 dark:text-blue-300 hover:underline"
                    data-testid="judge-open-step"
                    @click="$emit('open-step', c.tool_execution_id)"
                >
                    {{ $t('judge.openStep', { step: stepOf(c.tool_execution_id) }) }}
                    <UIcon name="i-heroicons-arrow-right" class="w-3 h-3 rtl:-scale-x-100" />
                </button>
                <button
                    v-if="c.key === 'reaction' && hasNext"
                    type="button"
                    class="mt-2 me-4 inline-flex items-center gap-1 font-medium text-blue-700 dark:text-blue-300 hover:underline"
                    data-testid="judge-open-next"
                    @click="$emit('open-next')"
                >
                    {{ $t('judge.openNext') }}
                    <UIcon name="i-heroicons-arrow-right" class="w-3 h-3 rtl:-scale-x-100" />
                </button>
            </article>
        </div>

        <div v-if="passed.length" class="mt-2 rounded-md border border-line text-xs">
            <button
                type="button"
                class="w-full flex items-center gap-2 px-3 py-2 text-start hover:bg-surface-subtle"
                :aria-expanded="open"
                data-testid="judge-passed-toggle"
                @click="open = !open"
            >
                <UIcon name="i-heroicons-check-circle" class="w-4 h-4 text-green-600 dark:text-green-400" />
                <span class="text-ink">{{ $t(passed.length === 1 ? 'judge.passedOne' : 'judge.passedMany', { n: passed.length }) }}</span>
                <span v-if="judgement.quality != null" class="ms-auto text-ink-muted tabular-nums">{{ $t('judge.quality', { n: judgement.quality }) }}</span>
                <UIcon name="i-heroicons-chevron-down" class="w-3.5 h-3.5 text-ink-muted transition-transform" :class="[open ? 'rotate-180' : '', judgement.quality == null ? 'ms-auto' : '']" />
            </button>
            <dl v-if="open" class="border-t border-line-subtle px-3 py-2 space-y-1" data-testid="judge-passed-list">
                <div v-for="(c, i) in passed" :key="c.key + i" class="flex items-start justify-between gap-4">
                    <dt v-text-dir class="text-ink-2 min-w-0">{{ c.question && c.source !== 'builtin' ? c.question : checkLabel(c.key, t, te) }}</dt>
                    <dd class="text-ink-muted shrink-0 tabular-nums">{{ answerText(c) }}</dd>
                </div>
            </dl>
        </div>

        <p v-if="footnote" class="mt-2 text-2xs text-ink-muted" data-testid="judge-footnote">{{ footnote }}</p>
    </section>
</template>

<script setup lang="ts">
import JudgePill from '~/components/console/JudgePill.vue'
import {
    causeLabel, checkLabel, isLive, issueLabel, liveProblems, passedChecks, unconfirmedProblems,
    PILL, PILL_TONE, type Judgement, type JudgeCheck,
} from '~/utils/judge'

const props = defineProps<{
    judgement: Judgement
    /** Tool execution id -> its step's title in the timeline. */
    steps: Record<string, string>
    /** There is a later prompt to open (it is what "user corrected" quotes). */
    hasNext?: boolean
}>()
defineEmits<{ (e: 'open-step', toolExecutionId: string): void; (e: 'open-next'): void }>()
const { t, te, locale } = useI18n()

const open = ref(false)
watch(() => props.judgement, () => { open.value = false })

const shown = computed(() => [...liveProblems(props.judgement), ...unconfirmedProblems(props.judgement)])
const passed = computed(() => passedChecks(props.judgement))
const stepOf = (id: string) => props.steps[id]

const percent = (v: number) => new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 0 }).format(v)
// The second look does not give a probability, and a user's correction is a fact.
const sure = (c: JudgeCheck) => (c.found_by === 'first' && c.probability != null && c.key !== 'reaction' ? percent(c.probability) : '')

const verdictText = (c: JudgeCheck) => t(c.verdict ? `judge.verdict.${c.verdict}` : 'judge.verdict.none')
const verdictTone = (c: JudgeCheck) =>
    c.verdict === 'confirmed' ? PILL_TONE.bad : c.verdict === 'rejected' ? PILL_TONE.neutral : PILL_TONE.warn

const answerText = (c: JudgeCheck) => {
    if (!c.answer) return '—'
    const text = te(`judge.answers.${c.answer}`) ? t(`judge.answers.${c.answer}`) : c.answer
    return c.probability != null && c.key !== 'reaction' ? t('judge.answerSure', { answer: text, percent: percent(c.probability) }) : text
}

const reason = computed(() => (te(`judge.reasons.${props.judgement.reason}.title`) ? props.judgement.reason : 'judge_failed'))
const reasonText = computed(() => t(`judge.reasons.${reason.value}.title`))
const reasonHint = computed(() => t(`judge.reasons.${reason.value}.hint`))

const footnote = computed(() => {
    const j = props.judgement
    const parts: string[] = []
    if (j.first_model) parts.push(t('judge.checkedBy', { model: j.first_model }))
    if (j.double_checked) parts.push(j.second_model ? t('judge.doubleCheckedBy', { model: j.second_model }) : t('judge.doubleChecked'))
    if (j.sampled) parts.push(t('judge.sampled'))
    return parts.join(' · ')
})
</script>
