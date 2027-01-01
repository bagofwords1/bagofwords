<template>
    <!-- What the judge found in the runs on screen; picking one filters to it. -->
    <div v-if="problems.length" class="flex items-center gap-2 mt-2.5 flex-wrap" data-testid="problems-strip">
        <span class="text-xs text-ink-muted me-0.5 flex-shrink-0">{{ $t('monitoring.diagnosis.problemsInRuns') }}</span>
        <button
            v-for="p in rows"
            :key="p.issue"
            type="button"
            :title="$t('monitoring.diagnosis.problemTitle', { n: p.runs, confirmed: p.confirmed })"
            :aria-pressed="p.active"
            class="inline-flex items-center gap-2 h-7 px-2.5 rounded-md text-xs whitespace-nowrap ring-1 ring-inset transition-colors"
            :class="p.active
                ? 'bg-blue-50 dark:bg-blue-950 ring-blue-200 dark:ring-blue-800'
                : 'bg-white dark:bg-gray-900 ring-gray-200 dark:ring-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800'"
            :data-testid="`problem-${p.issue}`"
            @click="$emit('toggle', { q: p.q, active: p.active })"
        >
            <span :class="p.active ? 'text-blue-700 dark:text-blue-300' : 'text-gray-900 dark:text-white'">{{ p.label }}</span>
            <span class="text-ink-muted tabular-nums">{{ p.runs.toLocaleString() }}</span>
        </button>
    </div>
</template>

<script setup lang="ts">
import type { Problem } from '~/composables/useDiagnosisQuery'
import { containsTerms } from '~/utils/diagnosisQuery'
import { issueLabel } from '~/utils/judge'

const props = defineProps<{ problems: Problem[]; query: string }>()
defineEmits<{ (e: 'toggle', term: { q: string; active: boolean }): void }>()
const { t, te } = useI18n()

const rows = computed(() => props.problems.map((p) => {
    const q = `judge.issue:${p.issue}`
    return { ...p, q, label: issueLabel(p.issue, t, te), active: containsTerms(props.query, q) }
}))
</script>
