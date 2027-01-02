<template>
  <OnboardingAgentStep :ds-id="dsId" section="instructions" />
</template>

<script setup lang="ts">
definePageMeta({ auth: true, layout: 'onboarding' })
import OnboardingAgentStep from '~/components/onboarding/OnboardingAgentStep.vue'

const route = useRoute()
const dsId = computed(() => String(route.params.ds_id || ''))
</script>
