<template>
  <div class="flex justify-center py-40 px-5 sm:px-0">
    <div class="w-full sm:w-1/3 bg-white dark:bg-gray-900 rounded-lg shadow p-8 flex flex-col items-center">
      <!-- While verifying, show a neutral spinner so we never flash the wrong
           platform's branding — platformType is only known after the API call. -->
      <div v-if="loading" class="flex flex-col items-center">
        <Icon name="heroicons:arrow-path" class="w-12 h-12 mb-4 text-blue-500 animate-spin" />
        <div class="text-blue-500 font-medium">Verifying...</div>
      </div>
      <template v-else>
      <div class="mb-4">
        <img v-if="platformType === 'teams'" src="/icons/teams.png" alt="Teams" class="w-12 h-12" />
        <img v-else-if="platformType === 'whatsapp'" src="/icons/whatsapp.png" alt="WhatsApp" class="w-12 h-12" />
        <img v-else-if="platformType === 'google_chat'" src="/icons/google_chat.png" alt="Google Chat" class="w-12 h-12" />
        <img v-else-if="platformType === 'slack'" src="/icons/slack.png" alt="Slack" class="w-12 h-12" />
        <!-- Channel unknown (the request failed before the server named it):
             a neutral icon, never another channel's branding. -->
        <Icon v-else name="heroicons:chat-bubble-left-right" class="w-12 h-12 text-gray-400" />
      </div>
      <h1 class="font-bold text-lg mb-2">{{ platformLabel ? `Verify your ${platformLabel} account` : 'Verify your account' }}</h1>
      <p class="mt-3 text-sm text-gray-700 dark:text-gray-300 text-center mb-6">
        {{ platformLabel ? `Please follow the instructions below to activate your ${platformLabel} integration.` : 'Please follow the instructions below to activate your chat integration.' }}
      </p>
      <div v-if="success && alreadyVerified" class="text-blue-600 font-medium text-center">
        <Icon name="heroicons:information-circle" class="inline w-6 h-6 me-1" />
        {{ message || 'Your account is already verified.' }}
      </div>
      <div v-else-if="success" class="text-green-600 font-medium text-center">
        <Icon name="heroicons:check-circle" class="inline w-6 h-6 me-1" />
        Your account has been verified! You can now use {{ platformLabel }} integration.
      </div>
      <div v-else-if="error" class="text-red-600 font-medium text-center">
        <Icon name="heroicons:x-circle" class="inline w-6 h-6 me-1" />
        Verification failed: {{ error }}
      </div>
      </template>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRoute } from 'vue-router'

definePageMeta({ auth: true, permissions: ['create_reports'], layout: 'default' })

const route = useRoute()
const verifyCode = route.params.verify_code

const loading = ref(true)
const success = ref(false)
const alreadyVerified = ref(false)
const message = ref('')
const error = ref('')
// Unknown until the server names it: never assume a channel.
const platformType = ref(null)

const platformLabel = computed(() => {
  const labels = { slack: 'Slack', teams: 'Microsoft Teams', whatsapp: 'WhatsApp', google_chat: 'Google Chat', email: 'Email' }
  return labels[platformType.value] || ''
})

// The request itself failed (no JSON answer): say why in words a user can act on.
const httpErrorMessage = (err) => {
  const status = err?.statusCode ?? err?.status ?? err?.response?.status
  if (status === 401) return 'Your session has expired. Please sign in again and reopen the link.'
  if (status === 403) return "You don't have permission to complete this verification."
  if (status === 404) return 'This verification link was not found.'
  const detail = err?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  return status ? `Server error (${status}). Please try again later.` : 'Could not reach the server. Please check your connection and try again.'
}

// When completing failed without naming the channel, ask the public
// token endpoint which channel the link belongs to.
const lookupPlatform = async () => {
  if (platformType.value) return
  try {
    const res = await useMyFetch(`/api/settings/integrations/verify/${verifyCode}`, { method: 'GET' })
    if (res.data.value?.platform_type) platformType.value = res.data.value.platform_type
  } catch {}
}

const verify = async () => {
  loading.value = true
  error.value = ''
  success.value = false
  alreadyVerified.value = false
  message.value = ''
  try {
    const res = await useMyFetch(`/api/settings/integrations/verify/${verifyCode}/complete`, {
      method: 'POST'
    })
    if (res.data.value && res.data.value.success) {
      success.value = true
      alreadyVerified.value = !!res.data.value.already_verified
      message.value = res.data.value.message || ''
      if (res.data.value.platform_type) {
        platformType.value = res.data.value.platform_type
      }
    } else if (res.data.value) {
      error.value = res.data.value.error || 'Verification could not be completed.'
      if (res.data.value.platform_type) {
        platformType.value = res.data.value.platform_type
      }
    } else {
      error.value = httpErrorMessage(res.error?.value)
    }
  } catch (e) {
    error.value = httpErrorMessage(e)
  }
  if (error.value) await lookupPlatform()
  loading.value = false
}

onMounted(verify)
</script>

<style scoped>
.text-green-600 { color: #16a34a; }
.text-red-600 { color: #dc2626; }
.text-blue-600 { color: #2563eb; }
</style>
