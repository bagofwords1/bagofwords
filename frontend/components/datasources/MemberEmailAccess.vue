<template>
  <!-- A connection that signs each member in by their own BOW login email
       (KMS Lighthouse secret key). There is no form: a member is signed in
       until they sign out, and Sign in is one press. Shows who they are
       signed in as, that they signed out, or that the source does not know
       their email. -->
  <div data-testid="member-email-access">
    <div class="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs">
      <span class="inline-flex items-start gap-1.5 min-w-0" :class="toneClass" role="status" :data-state="state">
        <UIcon :name="icon" class="w-3.5 h-3.5 mt-px shrink-0" />
        <span class="break-words">{{ label }}</span>
      </span>
      <button
        v-if="state === 'refused' || state === 'signedOut'"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
        :disabled="busy !== ''"
        data-testid="member-email-sign-in"
        @click="check"
      >
        <Spinner v-if="busy === 'in'" class="w-3 h-3" />
        {{ busy === 'in' ? $t('memberEmail.signingIn') : $t('data.signIn') }}
      </button>
      <button
        v-if="state === 'ready'"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-600 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
        :disabled="busy !== ''"
        data-testid="member-email-check"
        @click="check"
      >
        <Spinner v-if="busy === 'in'" class="w-3 h-3" />
        {{ busy === 'in' ? $t('memberEmail.checking') : $t('memberEmail.checkAccess') }}
      </button>
      <button
        v-if="state === 'ready' || state === 'connected'"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-600 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
        :disabled="busy !== ''"
        data-testid="member-email-sign-out"
        @click="signOut"
      >
        <Spinner v-if="busy === 'out'" class="w-3 h-3" />
        {{ busy === 'out' ? $t('memberEmail.signingOut') : $t('data.signOut') }}
      </button>
    </div>
    <p v-if="failure" role="alert" class="mt-1.5 text-xs text-red-600 dark:text-red-400 whitespace-pre-wrap break-words" data-testid="member-email-failure">{{ failure }}</p>
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'

const props = defineProps<{
  connectionId?: string | null
  userStatus?: Record<string, any> | null
}>()
const emit = defineEmits<{ (e: 'checked', result: { success: boolean; message?: string }): void }>()

const { t } = useI18n()
// '' idle, 'in' a sign-in or access check is running, 'out' a sign-out is.
const busy = ref<'' | 'in' | 'out'>('')
const failure = ref('')

// connected: the source accepted a check. ready: nothing checked yet (the
// member is signed in on first use). signedOut: they chose Sign out. refused:
// the source did not accept their email. unverified: their BOW email cannot
// be used to name them.
const state = computed<'connected' | 'ready' | 'signedOut' | 'refused' | 'unverified'>(() => {
  const status = props.userStatus || {}
  if (status.has_user_credentials) return status.connection === 'success' ? 'connected' : 'ready'
  if (!status.account_identity) return 'unverified'
  return status.connection === 'offline' ? 'refused' : 'signedOut'
})
const email = computed(() => String(props.userStatus?.account_identity || ''))
const label = computed(() => t(`memberEmail.${state.value}`, { email: email.value }))
const icon = computed(() => ({
  connected: 'heroicons-check-circle',
  ready: 'heroicons-user-circle',
  signedOut: 'heroicons-arrow-right-on-rectangle',
  refused: 'heroicons-exclamation-triangle',
  unverified: 'heroicons-exclamation-circle',
}[state.value]))
const toneClass = computed(() => ({
  connected: 'text-green-700 dark:text-green-400',
  ready: 'text-gray-600 dark:text-gray-300',
  signedOut: 'text-gray-600 dark:text-gray-300',
  refused: 'text-amber-700 dark:text-amber-400',
  unverified: 'text-gray-600 dark:text-gray-300',
}[state.value]))

async function check() {
  if (!props.connectionId || busy.value) return
  busy.value = 'in'
  failure.value = ''
  try {
    const { data, error } = await useMyFetch(`/connections/${props.connectionId}/test-my-credentials`, { method: 'POST' })
    const result = (data.value as any) || null
    if (error.value || !result) {
      failure.value = t('memberEmail.checkFailed')
      emit('checked', { success: false })
      return
    }
    if (!result.success) failure.value = String(result.message || t('memberEmail.checkFailed'))
    emit('checked', { success: !!result.success, message: result.message })
  } finally {
    busy.value = ''
  }
}

async function signOut() {
  if (!props.connectionId || busy.value) return
  busy.value = 'out'
  failure.value = ''
  try {
    const { error } = await useMyFetch(`/connections/${props.connectionId}/my-credentials`, { method: 'DELETE' })
    if (error.value) failure.value = t('memberEmail.signOutFailed')
    emit('checked', { success: false })
  } finally {
    busy.value = ''
  }
}
</script>
