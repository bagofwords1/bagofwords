<template>
  <!-- Hand an automation to someone else. Nothing changes until they accept:
       it will run as them, on their access, so they have to agree to it. -->
  <section :data-testid="testidPrefix">
    <h4 class="text-xs font-semibold text-gray-700 dark:text-gray-300">{{ $t('transfers.ownerSection') }}</h4>
    <div v-if="pending" class="mt-1.5 flex items-center gap-2 rounded border border-blue-100 bg-blue-50/60 dark:border-blue-900/60 dark:bg-blue-950/30 px-2 py-1.5 text-2xs text-gray-700 dark:text-gray-300" :data-testid="`${testidPrefix}-pending`">
      <UIcon name="i-heroicons-arrows-right-left" class="w-3.5 h-3.5 shrink-0 text-blue-500" />
      <i18n-t keypath="transfers.waitingFor" tag="span" class="flex-1 min-w-0 truncate">
        <template #person><bdi class="font-medium">{{ pending.to_user_name }}</bdi></template>
      </i18n-t>
      <button type="button" class="shrink-0 text-blue-600 hover:underline dark:text-blue-400" :data-testid="`${testidPrefix}-withdraw`" @click="withdraw">
        {{ $t('transfers.withdraw') }}
      </button>
    </div>
    <template v-else>
      <p class="text-2xs text-ink-muted mt-0.5 mb-2">{{ $t(automationType === 'trigger' ? 'transfers.ownerHint' : 'transfers.ownerHintTask') }}</p>
      <UButton size="2xs" color="gray" variant="soft" icon="i-heroicons-arrows-right-left" :data-testid="`${testidPrefix}-open`" @click="open = true">
        {{ $t('transfers.transfer') }}
      </UButton>
    </template>

    <UModal v-model="open" :ui="{ width: 'sm:max-w-md' }">
      <div class="p-5 space-y-3" :data-testid="`${testidPrefix}-dialog`">
        <h3 class="text-sm font-semibold text-gray-900 dark:text-white">{{ $t('transfers.dialogTitle') }}</h3>
        <p class="text-xs text-ink-muted leading-relaxed">{{ $t('transfers.dialogHelp') }}</p>
        <USelectMenu v-model="toUserId" :options="targets" searchable value-attribute="id" option-attribute="label"
                     size="sm" :placeholder="$t('transfers.pickPerson')" :data-testid="`${testidPrefix}-person`">
          <template #label>
            <span class="truncate text-xs">{{ targets.find((o) => o.id === toUserId)?.label || $t('transfers.pickPerson') }}</span>
          </template>
        </USelectMenu>
        <p v-if="shared" class="text-2xs text-amber-700 dark:text-amber-300">{{ $t('transfers.sharedNeedsAdmin') }}</p>
        <UCheckbox v-if="automationType === 'trigger'" v-model="rotate" :label="$t('transfers.rotate')" :data-testid="`${testidPrefix}-rotate`" />
        <div class="flex justify-end gap-2 pt-1">
          <UButton size="xs" color="gray" variant="ghost" @click="open = false">{{ $t('common.cancel') }}</UButton>
          <UButton size="xs" color="blue" :loading="asking" :disabled="!toUserId" :data-testid="`${testidPrefix}-send`" @click="ask">
            {{ $t('transfers.send') }}
          </UButton>
        </div>
      </div>
    </UModal>
  </section>
</template>

<script setup lang="ts">
const props = withDefaults(defineProps<{
  automationType: 'trigger' | 'scheduled_task' | 'watch'
  automationId: string
  ownerId?: string | null
  // Shared things only go to an admin (the server checks it too).
  shared?: boolean
  testidPrefix?: string
}>(), { ownerId: null, shared: false, testidPrefix: 'transfer' })

const { t } = useI18n()
const toast = useToast()

const targets = ref<{ id: string; label: string }[]>([])
const pending = ref<any | null>(null)
const open = ref(false)
const toUserId = ref('')
const rotate = ref(false)
const asking = ref(false)

async function load() {
  if (!props.automationId) return
  const [m, out] = await Promise.all([
    useMyFetch('/organization/members'),
    useMyFetch('/automation-transfers', { query: { direction: 'outgoing' } }),
  ])
  // The current owner is not a choice for the new one.
  targets.value = ((m.data.value as any[]) || [])
    .filter((u: any) => String(u.id) !== String(props.ownerId || ''))
    .map((u: any) => ({ id: String(u.id), label: u.name ? `${u.name} (${u.email})` : u.email }))
  pending.value = (((out.data.value as any)?.transfers) || []).find((x: any) => x.automation_id === props.automationId) || null
}

async function ask() {
  asking.value = true
  try {
    const res = await useMyFetch('/automation-transfers', {
      method: 'POST',
      body: { automation_type: props.automationType, automation_id: props.automationId, to_user_id: toUserId.value, rotate_secret: rotate.value },
    })
    if ((res as any).error?.value) throw (res as any).error.value
    pending.value = res.data.value
    open.value = false
    toast.add({ title: t('transfers.sent', { person: (res.data.value as any)?.to_user_name || '' }) })
  } catch (e: any) {
    toast.add({ title: t('common.error'), description: e?.data?.detail || t('transfers.failed'), color: 'red' })
  } finally { asking.value = false }
}

async function withdraw() {
  if (!pending.value) return
  const res = await useMyFetch(`/automation-transfers/${pending.value.id}/cancel`, { method: 'POST' })
  if (!(res as any).error?.value) pending.value = null
}

watch(() => props.automationId, () => load(), { immediate: true })
</script>
