<template>
  <!-- The onboarding's own frame (logo, welcome, the three steps), with the
       agent's step in the place every other step's content goes. -->
  <div class="min-h-screen bg-gray-50 dark:bg-gray-900 flex items-center justify-center py-6 px-4" data-testid="onboarding-agent-step">
    <div class="w-full max-w-6xl">
      <OnboardingView :forced-step-key="finished ? 'instructions_added' : current === 'data' ? 'schema_selected' : 'instructions_added'" :hide-next-button="true" :title="title" :all-done="finished" force-completed stay wide>
        <template #description>
          <span v-if="!finished && step.name" class="inline-flex max-w-full items-center gap-1.5 rounded-full bg-gray-100 dark:bg-gray-800 py-0.5 pe-2.5 ps-1.5 align-middle text-xs font-medium text-gray-900 dark:text-gray-100 me-1.5" data-testid="onboarding-agent-chip">
            <DataSourceIcon v-for="conn in step.connections.slice(0, 2)" :key="conn.id" :type="conn.type" :connector-key="conn.connector_key" class="h-3.5" />
            <span class="truncate" dir="auto">{{ step.name }}</span>
          </span>
          <span>{{ description }}</span>
        </template>
        <template v-for="slot in ['schema', 'instructions']" :key="slot" #[slot]>
          <div class="h-[27rem] max-h-[calc(100dvh-16rem)] min-h-[20rem]">
            <AgentBuilder
              v-if="dsId"
              :key="dsId + current"
              mode="onboarding"
              embedded
              :ds-id="dsId"
              :section="current"
              @step="step = $event"
              @next="onDataDone"
              @complete="completeOnboarding"
              @finish="onFinish"
            />
          </div>
        </template>
      </OnboardingView>
      <div class="text-center mt-6 h-5">
        <button v-if="!finished" type="button" class="text-gray-500 dark:text-gray-400 hover:text-gray-700 text-sm" :disabled="leaving" @click="skipForNow">{{ $t('onboarding.skip') }}</button>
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
// What the builder has on screen, and the agent it is about: the frame's title and line say it.
const step = ref<{ screen: string; name: string; connections: any[] }>({ screen: '', name: '', connections: [] })
// Normally the route decides the step. If the backend already counts
// onboarding as complete, onboarding routes redirect home, so the other step
// is then shown in place, without navigating.
const inPlace = ref<'data' | 'instructions' | null>(null)
const current = computed(() => inPlace.value || props.section)
watch(() => props.section, () => { inPlace.value = null })

const title = computed(() => {
  if (finished.value) return t('onboarding.steps.doneTitle')
  if (step.value.screen === 'tables') return t('onboarding.steps.schemaTitle')
  if (step.value.screen === 'tools') return t('agentBuilder.prop.tools')
  if (step.value.screen === 'files') return t('agentBuilder.prop.files')
  return t('onboarding.steps.instructionsTitle')
})
const description = computed(() => {
  if (finished.value) return ''
  const key = ['tables', 'tools', 'files', 'instructions'].includes(step.value.screen) ? step.value.screen : 'instructions'
  return t(`agentBuilder.step.${key}`)
})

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
