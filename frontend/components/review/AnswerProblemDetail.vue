<template>
    <!-- What is behind a "the judge confirmed this in N answers" item: a fix to
         try, and some of the answers, as far as this reader may see them. -->
    <div class="text-xs" data-testid="answer-problem-detail">
        <UIcon v-if="loading" name="i-heroicons-arrow-path" class="w-4 h-4 animate-spin text-ink-muted" />
        <template v-else>
            <p v-if="context?.check" v-text-dir.align class="mb-2 text-ink-2">{{ context.check }}</p>
            <p v-if="fix" v-text-dir.align class="mb-2.5 text-ink" data-testid="answer-problem-fix">
                <span class="font-medium">{{ $t('reviewFeed.suggestedFix') }}</span> {{ fix }}
            </p>
            <ul v-if="examples.length" class="space-y-2">
                <li v-for="e in examples" :key="e.completion_id" class="rounded-md border border-line bg-surface px-3 py-2" data-testid="answer-problem-example">
                    <button type="button" v-text-dir class="text-start font-medium text-ink hover:underline break-words" @click="$emit('open', e)">{{ e.question }}</button>
                    <p v-if="e.why" v-text-dir.align class="mt-1 text-ink-2">{{ e.why }}</p>
                    <blockquote v-if="e.quote" v-text-dir.align class="mt-1 border-s-2 border-line-strong ps-2 font-mono text-2xs text-ink-2 whitespace-pre-wrap break-words">{{ e.quote }}</blockquote>
                </li>
            </ul>
            <p v-else class="text-ink-muted">{{ $t('reviewFeed.noExamples') }}</p>
        </template>
    </div>
</template>

<script setup lang="ts">
export interface AnswerExample {
    question: string
    why?: string | null
    quote?: string | null
    fix?: string | null
    report_id: string
    completion_id: string
}

const props = defineProps<{ itemId: string }>()
defineEmits<{ (e: 'open', example: AnswerExample): void }>()

const loading = ref(true)
const context = ref<{ check?: string; examples: AnswerExample[] } | null>(null)
const examples = computed(() => context.value?.examples || [])
const fix = computed(() => examples.value.find(e => e.fix)?.fix || '')

onMounted(async () => {
    const { data } = await useMyFetch<any>(`/api/review/${props.itemId}/training-context`, { method: 'GET' })
    context.value = data.value
    loading.value = false
})
</script>
