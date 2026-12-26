<template>
  <div class="min-h-screen bg-gray-50 dark:bg-gray-900 flex items-center justify-center py-12 px-4">
    <div class="w-full max-w-6xl">
      <OnboardingView forcedStepKey="llm_configured" :hideNextButton="true">
        <template #llm>
          <LLMProviderTypePicker v-if="!form.type" :types="chatProviderTypes" @select="form.startNew" />

          <form v-else class="space-y-6" @submit.prevent="saveAndContinue">
            <div class="flex items-center gap-2">
              <button type="button" class="flex items-center gap-1 text-sm text-ink-muted hover:text-ink-2" data-testid="provider-back" @click="form.clear()">
                <Icon name="heroicons:chevron-left" class="w-4 h-4 rtl:rotate-180" />
                {{ $t('settings.llms.form.providers') }}
              </button>
              <span class="text-ink-subtle" aria-hidden="true">/</span>
              <LLMProviderIcon :provider="form.type" :icon="true" class="w-5 h-5" />
              <span class="text-sm font-medium text-ink">{{ form.typeName }}</span>
            </div>

            <LLMProviderConnectionFields :key="form.type" :form="form" />

            <LLMProviderModelsTable :form="form">
              <LLMLiteLLMModelsPanel
                v-if="isLiteLLM(form.type)"
                class="mb-3"
                :credentials="form.sentCreds()"
                :provider-name="form.name"
                @update:selection="form.proxySelection = $event"
              />
            </LLMProviderModelsTable>

            <div class="flex flex-wrap items-center justify-end gap-2 border-t border-line pt-4">
              <LLMProviderStatus :form="form" class="flex-1 basis-40" />
              <UTooltip :text="$t('onboarding.llm.chargesMayOccur')">
                <UButton type="button" color="white" :loading="form.testing" :disabled="!form.canTest" data-testid="provider-test" @click="form.test()">
                  {{ form.testing ? $t('onboarding.llm.testing') : $t('onboarding.llm.testConnection') }}
                </UButton>
              </UTooltip>
              <UTooltip :text="$t('onboarding.llm.passTestFirst')" :prevent="!!form.testResult?.ok">
                <UButton type="submit" color="blue" :loading="continuing" :disabled="!canContinue" data-testid="provider-submit">
                  {{ continuing ? $t('onboarding.llm.saving') : $t('onboarding.llm.saveNext') }}
                </UButton>
              </UTooltip>
            </div>
          </form>
        </template>
      </OnboardingView>
      <div class="text-center mt-6">
        <button @click="skipForNow" class="text-gray-500 dark:text-gray-400 hover:text-gray-700 text-sm">{{ $t('onboarding.skip') }}</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import OnboardingView from '@/components/onboarding/OnboardingView.vue'
import { isLiteLLM, servesOnlyDecisions } from '~/utils/llmProviderTypes'

definePageMeta({ auth: true, layout: 'onboarding' })

const { updateOnboarding } = useOnboarding()
const router = useRouter()
const toast = useToast()
const { t } = useI18n()

// The same form as Settings → Models. Here the connection must work before
// going on: the next steps need a model that answers.
const form = useLlmProviderForm({ needsChatModel: true })
onMounted(() => form.load().catch(error => console.error('Failed to load LLM providers:', error)))

// The first provider has to be one the agent can chat on.
const chatProviderTypes = computed(() => form.types.filter(p => !servesOnlyDecisions(p.type)))

const continuing = ref(false)
const canContinue = computed(() => form.canSave && !!form.testResult?.ok && !continuing.value)

async function saveAndContinue() {
  if (!canContinue.value) return
  continuing.value = true
  try {
    const result = await form.save()
    if (!result.ok) {
      toast.add({ title: t('onboarding.llm.failedSave'), description: result.error, color: 'red' })
      return
    }
    await updateOnboarding({ current_step: 'data_source_created' as any })
    router.push('/onboarding/data')
  } finally {
    continuing.value = false
  }
}

async function skipForNow() { await updateOnboarding({ dismissed: true }); router.push('/') }
</script>
