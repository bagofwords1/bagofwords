<template>
    <!-- Shown where a person connects their own account: what Monitoring will
         show other people about conversations that use this connection. -->
    <p
        v-if="info"
        class="flex items-start gap-1.5 text-2xs text-ink-muted"
        data-testid="connection-privacy-note"
        :data-level="info.monitoring_level"
    >
        <UIcon :name="isPrivate ? 'i-heroicons-lock-closed' : 'i-heroicons-eye'" class="w-3.5 h-3.5 flex-shrink-0 mt-px" />
        <span>{{ text }}</span>
    </p>
</template>

<script setup lang="ts">
const props = defineProps<{ connectionId?: string | null }>()
const { t } = useI18n()

interface PrivacyInfo { monitoring_level: 'full' | 'metadata'; admins_may_reveal: boolean }
const info = ref<PrivacyInfo | null>(null)
const isPrivate = computed(() => info.value?.monitoring_level === 'metadata')
const text = computed(() => {
    if (!info.value) return ''
    if (!isPrivate.value) return t('data.privacyNote.full')
    return info.value.admins_may_reveal ? t('data.privacyNote.metadataReveal') : t('data.privacyNote.metadata')
})

watch(() => props.connectionId, async (id) => {
    info.value = null
    if (!id) return
    const { data, error } = await useMyFetch<PrivacyInfo>(`/connections/${id}/monitoring-privacy`, { method: 'GET' })
    // The note is an aid: when it cannot be loaded, the sign-in still works.
    if (props.connectionId === id && !error.value && data.value) info.value = data.value as PrivacyInfo
}, { immediate: true })
</script>
