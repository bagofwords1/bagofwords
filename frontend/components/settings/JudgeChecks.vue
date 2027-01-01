<template>
    <!-- What the judge asks: the built-in checks (not editable) and your own. -->
    <div class="space-y-6 ps-4 border-s-2 border-line">
        <div data-testid="judge-builtin-checks">
            <div class="text-sm font-medium text-ink">{{ $t('settings.judge.builtin.title') }}</div>
            <p class="mt-1 text-sm text-ink-muted leading-relaxed">{{ $t('settings.judge.builtin.description') }}</p>
            <dl class="mt-3 bow-table-card divide-y divide-line-subtle">
                <div v-for="key in JUDGE_CHECKS" :key="key" class="px-4 py-2.5">
                    <dt class="text-sm text-ink">{{ $t(`judge.checks.${key}`) }}</dt>
                    <dd class="mt-0.5 text-xs text-ink-muted">{{ $t(`judge.checkHints.${key}`) }}</dd>
                </div>
            </dl>
        </div>
        <JudgeQuestions harness-id="default" />
    </div>
</template>

<script setup lang="ts">
import JudgeQuestions from '~/components/settings/JudgeQuestions.vue'
import { JUDGE_CHECKS } from '~/utils/judge'
</script>
