<template>
        <UButton v-if="canConfigure" color="gray" data-testid="tinker-settings" @click="editing = true">
          <span class="size-2 rounded-full" :class="configured ? 'bg-emerald-500' : 'bg-gray-400'" />
          Tinker <UIcon name="i-heroicons-cog-6-tooth" class="size-4 text-ink-muted" />
        </UButton>
    <UModal v-if="canConfigure" v-model="editing">
      <div class="space-y-5 p-6">
        <div class="flex items-center gap-3">
          <span class="grid size-10 place-items-center rounded-lg bg-surface-muted"><UIcon name="i-heroicons-cpu-chip" class="size-6 text-ink-2" /></span>
          <div class="grow">
            <h3 class="font-semibold text-ink">Tinker</h3>
            <p class="text-xs text-ink-muted"><span v-if="configured" class="text-emerald-600">{{ t('modelTraining.connected') }} · </span>SFT · LoRA</p>
          </div>
          <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark" :aria-label="t('common.close')" @click="editing = false" />
        </div>
        <form class="space-y-5" @submit.prevent="save">
          <label class="block space-y-2 text-sm font-medium text-ink-2">
            <span>{{ t('modelTraining.apiKey') }}</span>
            <UInput v-model="apiKey" type="password" name="tinker-key" dir="ltr" autocomplete="new-password" :required="!configured" :placeholder="configured ? '••••••••' : ''" />
          </label>
          <div v-if="bases.length" class="divide-y divide-line text-xs">
            <div v-for="base in bases" :key="base.base_model" class="flex flex-wrap items-center gap-2 py-3">
              <div class="grow">
                <bdi class="font-medium text-ink">{{ base.base_model }}</bdi>
                <div class="mt-1 text-ink-muted">{{ t('modelTraining.context_window') }} · {{ base.context_window.toLocaleString() }}</div>
              </div>
              <bdi class="tabular-nums text-ink-2">{{ t('modelTraining.rate', { rate: base.training_rate }) }}</bdi>
            </div>
          </div>
          <p v-if="error" class="text-sm text-red-600" role="alert">{{ error }}</p>
          <div class="flex justify-end gap-2">
            <UButton color="gray" @click="editing = false">{{ t('common.cancel') }}</UButton>
            <UButton type="submit" color="blue" :loading="busy">{{ configured && !apiKey ? t('modelTraining.refresh') : t('modelTraining.save') }}</UButton>
          </div>
        </form>
      </div>
    </UModal>
</template>
<script setup lang="ts">
const { t } = useI18n()
const canConfigure = computed(() => useCan('manage_llm'))
const apiKey = ref('')
const bases = ref<any[]>([])
const configured = ref(false)
const editing = ref(false)
const busy = ref(false)
const error = ref('')
onMounted(async () => {
  if (canConfigure.value) {
    const r = await useMyFetch<any>('/model-training/tinker')
    configured.value = !!r.data.value?.configured
    bases.value = r.data.value?.models || []
  }
})
async function save() {
  busy.value = true
  error.value = ''
  try {
    const res = await useMyFetch<any>('/model-training/tinker', {
      method: 'PUT',
      body: { api_key: apiKey.value || null },
    })
    if (res.error.value) throw res.error.value
    configured.value = !!res.data.value?.configured
    bases.value = res.data.value?.models || []
    editing.value = false
  } catch {
    error.value = t('modelTraining.saveError')
  } finally {
    apiKey.value = ''
    busy.value = false
  }
}
watch(editing, () => { apiKey.value = '' })
</script>
