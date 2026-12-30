<template>
  <UModal v-model="open" :ui="{ width: 'sm:max-w-md' }">
    <div class="space-y-3 p-5" data-testid="watch-duplicate-dialog">
      <h3 class="text-sm font-semibold text-ink">{{ $t('watches.duplicate') }}</h3>
      <p class="text-xs text-ink-muted">{{ $t('watches.duplicateHelp') }}</p>
      <UInput v-model="name" size="sm" maxlength="120" :aria-label="$t('watches.title')" />
      <UCheckbox v-model="stop" :label="$t('watches.duplicateStop')" />
      <div class="flex justify-end gap-2">
        <UButton color="gray" variant="ghost" size="xs" @click="open = false">{{ $t('common.cancel') }}</UButton>
        <UButton color="blue" size="xs" :loading="busy" data-testid="watch-duplicate-confirm" @click="confirm">{{ $t('watches.duplicate') }}</UButton>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
const props = defineProps<{ watch: any }>()
const emit = defineEmits<{ (e: 'done', watch: any): void }>()
const open = defineModel<boolean>({ default: false })
const { act } = useWatches()
const { t } = useI18n()
const toast = useToast()
const name = ref('')
const stop = ref(true)
const busy = ref(false)
watch(open, (v) => { if (v) { name.value = t('watches.copyTitle', { title: props.watch.title }).slice(0, 120); stop.value = true } }, { immediate: true })

async function confirm() {
  busy.value = true
  const w = await act<any>(`/watches/${props.watch.id}/duplicate`, 'POST', { title: name.value.trim() || null, turn_off_copy: stop.value })
  busy.value = false
  if (!w) return
  toast.add({ title: t('watches.duplicated') })
  open.value = false
  emit('done', w)
}
</script>
