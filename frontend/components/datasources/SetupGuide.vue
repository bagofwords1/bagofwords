<template>
  <div v-if="guideSteps.length" class="rounded-lg border border-line bg-surface px-4 py-3" data-testid="setup-guide">
    <button type="button" class="flex w-full items-center justify-between gap-3 text-start" :aria-expanded="open" @click="open = !open">
      <span class="text-xs font-semibold text-ink">{{ $t('data.setupGuideTitle') }}</span>
      <span class="flex items-center gap-2 text-xs text-ink-muted">
        <span v-if="!open" class="nums">{{ guideSteps.length }}</span>
        <UIcon :name="open ? 'i-heroicons-chevron-up' : 'i-heroicons-chevron-down'" class="h-4 w-4" />
      </span>
    </button>
    <ol v-show="open" class="mt-3 space-y-3">
      <li v-for="(step, i) in guideSteps" :key="i" class="flex gap-2.5">
        <span class="nums w-4 flex-none pt-px text-xs leading-5 text-ink-muted">{{ i + 1 }}.</span>
        <div class="min-w-0 flex-1">
          <div v-if="stepText(step, i, 'title')" class="text-xs font-medium leading-5 text-ink">{{ stepText(step, i, 'title') }}</div>
          <div v-if="stepText(step, i, 'body')" class="mt-0.5 whitespace-pre-line text-xs leading-5 text-ink-muted">{{ stepText(step, i, 'body') }}</div>
          <div v-if="step.code" class="mt-1.5 flex items-start gap-2 rounded-md border border-line bg-surface-subtle py-1.5 pe-1.5 ps-2.5">
            <pre class="max-h-56 min-w-0 flex-1 overflow-x-auto whitespace-pre-wrap break-all py-0.5 text-xs leading-5 text-ink-2 rtl-no-flip" dir="ltr"><code>{{ step.code }}</code></pre>
            <UButton color="white" size="2xs" class="flex-none" @click="copyStep(step.code, i)">
              {{ copiedStep === i ? $t('data.setupGuideCopied') : (copyFailedStep === i ? $t('data.setupGuideCopyFailed') : $t('data.setupGuideCopy')) }}
            </UButton>
          </div>
        </div>
      </li>
    </ol>
  </div>
</template>

<script setup lang="ts">
import { tryCopyText } from '~/utils/clipboard'
import { computed, ref } from 'vue'

const props = withDefaults(defineProps<{
  type: string
  steps?: any[] | null
  defaultOpen?: boolean
}>(), { defaultOpen: true })

const { t, te } = useI18n()

const guideSteps = computed<any[]>(() => Array.isArray(props.steps) ? props.steps : [])
const open = ref(props.defaultOpen)
const copiedStep = ref<number | null>(null)
const copyFailedStep = ref<number | null>(null)

function stepText(step: any, i: number, key: 'title' | 'body'): string {
  const k = `data.setupGuides.${props.type}.${i}.${key}`
  return te(k) ? t(k) : String(step?.[key] || '')
}

async function copyStep(code: string, i: number) {
  const ok = await tryCopyText(code)
  if (ok) {
    copyFailedStep.value = null
    copiedStep.value = i
    setTimeout(() => { if (copiedStep.value === i) copiedStep.value = null }, 1500)
  } else {
    copiedStep.value = null
    copyFailedStep.value = i
    setTimeout(() => { if (copyFailedStep.value === i) copyFailedStep.value = null }, 2500)
  }
}
</script>
