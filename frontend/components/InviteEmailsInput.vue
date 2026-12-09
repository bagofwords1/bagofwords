<template>
    <!-- Many addresses in one field: typed, or pasted as a list (a spreadsheet
         column, "a, b; c", an Outlook To: line). Each becomes a chip; Enter,
         comma, semicolon, space, Tab and leaving the field turn the draft into chips. -->
    <div
        class="flex flex-wrap items-center gap-1 px-2 py-1.5 rounded-md border border-line bg-surface transition-shadow focus-within:ring-2 focus-within:ring-blue-500 focus-within:border-transparent"
        :class="{ 'opacity-60 cursor-not-allowed': disabled, 'cursor-text': !disabled }"
        data-testid="invite-emails-input"
        @click="focus"
    >
        <span
            v-for="email in modelValue"
            :key="email"
            class="inline-flex items-center gap-1 max-w-full ps-2 pe-1 py-0.5 rounded text-xs border"
            :class="problemFor(email)
                ? 'border-red-300 bg-red-50 text-red-700 dark:border-red-800 dark:bg-red-950/40 dark:text-red-300'
                : 'border-line bg-surface-muted text-ink-2'"
            :title="problemFor(email) || undefined"
            :data-testid="`invite-email-chip-${email}`"
            :data-invalid="problemFor(email) ? 'true' : undefined"
        >
            <UIcon v-if="problemFor(email)" name="i-heroicons-exclamation-circle-20-solid" class="w-3.5 h-3.5 shrink-0" />
            <span class="truncate" dir="ltr">{{ email }}</span>
            <button
                type="button"
                class="shrink-0 rounded-sm p-0.5 hover:bg-black/5 dark:hover:bg-white/10 disabled:cursor-not-allowed"
                :disabled="disabled"
                :aria-label="$t('settings.members.inviteRemoveEmail', { email })"
                @click.stop="remove(email)"
            >
                <UIcon name="i-heroicons-x-mark-20-solid" class="w-3 h-3" />
            </button>
        </span>
        <UInput
            ref="inputRef"
            v-model="draft"
            type="text"
            variant="none"
            :padded="false"
            size="sm"
            autocomplete="off"
            class="flex-1 min-w-40"
            input-class="py-0.5 px-1"
            :disabled="disabled"
            :placeholder="modelValue.length ? '' : placeholder"
            data-testid="invite-emails-draft"
            @keydown="onKeydown"
            @paste="onPaste"
            @blur="commit"
        />
    </div>
</template>

<script setup lang="ts">
import { isValidEmail, mergeEmails } from '~/utils/inviteEmails'

const props = withDefaults(defineProps<{
    modelValue: string[]
    /** email → why it can't be invited (already a member, send failed, …). */
    issues?: Record<string, string>
    placeholder?: string
    disabled?: boolean
}>(), { issues: () => ({}), placeholder: '', disabled: false })

const emit = defineEmits<{ 'update:modelValue': [string[]]; 'update:hasDraft': [boolean] }>()

const { t } = useI18n()
const draft = ref('')
const inputRef = ref<any>(null)
// Lets the parent enable Send for an address that is typed but not yet a chip.
watch(draft, v => emit('update:hasDraft', !!v.trim()))

function problemFor(email: string): string {
    if (!isValidEmail(email)) return t('settings.members.inviteInvalidEmail')
    return props.issues[email] || ''
}

/** Turn whatever is typed into chips. Safe to call any time (the parent does before sending). */
function commit() {
    if (!draft.value.trim()) { draft.value = ''; return }
    const next = mergeEmails(props.modelValue, draft.value)
    draft.value = ''
    if (next.length !== props.modelValue.length) emit('update:modelValue', next)
}

function remove(email: string) {
    emit('update:modelValue', props.modelValue.filter(e => e !== email))
    focus()
}

function onKeydown(e: KeyboardEvent) {
    if (e.isComposing) return
    if ([',', ';', ' '].includes(e.key) || ((e.key === 'Enter' || e.key === 'Tab') && draft.value.trim())) {
        // An empty draft lets Enter submit the form and Tab move on.
        if (e.key !== ' ' || draft.value.trim()) e.preventDefault()
        commit()
    } else if (e.key === 'Backspace' && !draft.value && props.modelValue.length) {
        // Backspace on an empty draft pulls the last chip back for editing.
        const last = props.modelValue[props.modelValue.length - 1]
        emit('update:modelValue', props.modelValue.slice(0, -1))
        draft.value = last
        e.preventDefault()
    }
}

function onPaste(e: ClipboardEvent) {
    const text = e.clipboardData?.getData('text') || ''
    // A single bare word pastes as text; anything list-like becomes chips.
    if (!/[\s,;<]/.test(text.trim())) return
    e.preventDefault()
    draft.value = draft.value + ' ' + text
    commit()
}

function focus() {
    if (props.disabled) return
    const el: HTMLInputElement | undefined = inputRef.value?.input ?? inputRef.value?.$el?.querySelector?.('input')
    el?.focus()
}

defineExpose({ commit, focus })
</script>
