<template>
  <!-- One screen tall: the builder scrolls inside its panes, the page does not. -->
  <div class="h-dvh min-h-[38rem] overflow-hidden bg-gray-50 dark:bg-gray-900 flex flex-col items-center px-4 py-5" data-testid="onboarding-agent-step">
    <div class="w-full h-full min-h-0 flex flex-col transition-[max-width] duration-200" :class="wide ? 'max-w-6xl' : 'max-w-2xl'">
      <!-- The same three steps the onboarding sidebar shows, as a header: the
           builder needs the width the sidebar would take. -->
      <header class="shrink-0 flex flex-wrap items-center gap-x-6 gap-y-2 px-1 pb-4">
        <div class="flex items-center gap-2.5">
          <img src="/assets/logo-128.png" alt="" class="w-7 h-7" />
          <span class="text-sm font-semibold text-ink">{{ $t('onboarding.fallbackTitle') }}</span>
        </div>
        <ol class="flex flex-1 items-center justify-center gap-3 text-xs">
          <li v-for="(step, index) in steps" :key="step.key" class="flex items-center gap-3" :aria-current="step.state === 'current' ? 'step' : undefined">
            <span class="flex items-center gap-2">
              <span
                class="w-5 h-5 rounded-full flex items-center justify-center font-medium"
                :class="step.state === 'done' ? 'bg-green-100 text-green-700 dark:bg-green-500/15 dark:text-green-400' : step.state === 'current' ? 'bg-gray-900 text-white dark:bg-white dark:text-gray-900' : 'bg-surface-muted text-ink-muted'"
              >
                <UIcon v-if="step.state === 'done'" name="i-heroicons-check-16-solid" class="w-3.5 h-3.5" />
                <span v-else>{{ index + 1 }}</span>
              </span>
              <span class="whitespace-nowrap" :class="step.state === 'current' ? 'font-medium text-ink' : 'text-ink-muted'">{{ step.title }}</span>
            </span>
            <span v-if="index < steps.length - 1" class="w-6 h-px bg-line-strong" aria-hidden="true"></span>
          </li>
        </ol>
        <button v-if="!finished" type="button" class="text-sm text-ink-muted hover:text-ink transition-colors" :disabled="leaving" @click="skipForNow">
          {{ $t('onboarding.skip') }}
        </button>
      </header>

      <div class="flex-1 min-h-0 rounded-xl border border-line bg-surface shadow-sm overflow-hidden" :class="wide ? '' : 'max-h-[46rem]'">
        <AgentBuilder
          v-if="dsId"
          :key="dsId + current"
          mode="onboarding"
          :ds-id="dsId"
          :section="current"
          @expanded="wide = $event"
          @next="onDataDone"
          @complete="completeOnboarding"
          @finish="onFinish"
        />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import AgentBuilder from '~/components/agentBuilder/AgentBuilder.vue'

const props = defineProps<{ dsId: string; section: 'data' | 'instructions' }>()

const { t } = useI18n()
const router = useRouter()
const { onboarding, fetchOnboarding, updateOnboarding } = useOnboarding()
const leaving = ref(false)
// The table diagram at full size gets the page's width.
const wide = ref(false)
// Normally the route decides the step. If the backend already counts
// onboarding as complete, onboarding routes redirect home, so the other step
// is then shown in place, without navigating.
const inPlace = ref<'data' | 'instructions' | null>(null)
const current = computed(() => inPlace.value || props.section)
watch(() => props.section, () => { inPlace.value = null })

const steps = computed(() => [
  { key: 'llm', title: t('onboarding.steps.llmTitle'), state: 'done' },
  { key: 'data', title: t('onboarding.steps.dataTitle'), state: current.value === 'data' ? 'current' : 'done' },
  { key: 'instructions', title: t('onboarding.steps.instructionsTitle'), state: finished.value ? 'done' : current.value === 'instructions' ? 'current' : 'pending' },
])

// Reading the state "from inside onboarding" keeps the backend from closing
// onboarding early just because the model and data steps are done.
onMounted(() => { fetchOnboarding({ in_onboarding: true }).catch(() => {}) })

const pathFor = (section: 'data' | 'instructions') => `/onboarding/data/${props.dsId}/${section === 'instructions' ? 'context' : 'schema'}`

// The tables step hands over without touching the stored onboarding state.
// Telling the backend "now on the instructions step" marks every earlier step
// done, and a new organization already owns built-in instructions, so the
// backend would count onboarding as complete and the middleware would send
// the user home before they ever saw this step. Finishing (below) completes it.
function onDataDone() {
  if (onboarding.value?.completed) { inPlace.value = 'instructions'; return }
  router.replace(pathFor('instructions'))
}

// Sent as soon as the last step is done, before a first agent's celebration
// asks where to go: closing the tab there must not reopen onboarding.
let completed = false
// Every step is done: the header shows it, and there is nothing left to skip.
const finished = ref(false)
async function completeOnboarding() {
  finished.value = true
  if (completed) return
  completed = true
  try {
    await updateOnboarding({ current_step: 'instructions_added' as any, completed: true as any, dismissed: false as any })
  } catch (e) {
    completed = false
    console.warn('Failed to update onboarding:', e)
  }
}

async function onFinish(then?: 'ask' | 'open' | 'stay') {
  await completeOnboarding()
  // Not awaited: route middleware can wait on the network and hang the click.
  if (then === 'ask') navigateTo({ path: '/reports/new', query: { agents: props.dsId } })
  else if (then === 'open') navigateTo(`/agents/${props.dsId}`)
  else navigateTo({ path: '/', query: { setup: 'done' } })
}

async function skipForNow() {
  if (leaving.value) return
  leaving.value = true
  try {
    await updateOnboarding({ dismissed: true })
  } catch (e) {
    console.warn('Failed to update onboarding:', e)
  } finally {
    leaving.value = false
  }
  router.push('/')
}
</script>
