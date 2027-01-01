<template>
    <UTooltip :text="hint" :prevent="!hint">
        <span :class="[PILL, PILL_TONE[tone]]" data-testid="judge-pill">{{ text }}</span>
    </UTooltip>
</template>

<script setup lang="ts">
import { liveProblems, PILL, PILL_TONE, type Judgement } from '~/utils/judge'

const props = defineProps<{ judgement: Judgement }>()
const { t } = useI18n()

const count = computed(() => liveProblems(props.judgement).length)
const text = computed(() => {
    const s = props.judgement.status
    if ((s === 'confirmed' || s === 'flagged') && count.value) return t(count.value === 1 ? 'judge.issuesOne' : 'judge.issuesMany', { n: count.value })
    return t(`judge.status.${s}`)
})
const tone = computed<keyof typeof PILL_TONE>(() => ({
    passed: 'good', confirmed: 'bad', flagged: 'warn', unconfirmed: 'neutral', not_scored: 'neutral',
} as const)[props.judgement.status] ?? 'neutral')
const hint = computed(() => (['flagged', 'unconfirmed'].includes(props.judgement.status) ? t(`judge.statusHint.${props.judgement.status}`) : ''))
</script>
