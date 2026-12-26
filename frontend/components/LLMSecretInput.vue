<template>
    <!-- A key or password: hidden while typed, with a button to check it.
         The field is always LTR while the button follows the page, so the room for
         it is set by the page's direction and not with `pe-`. -->
    <div class="relative">
        <input
            v-bind="$attrs"
            :value="modelValue ?? ''"
            :type="shown ? 'text' : 'password'"
            dir="ltr"
            autocomplete="new-password"
            spellcheck="false"
            class="bow-native-control w-full !pr-14 rtl:!pl-14 rtl:!pr-2.5"
            @input="$emit('update:modelValue', ($event.target as HTMLInputElement).value)"
        />
        <button
            type="button"
            class="absolute inset-y-0 end-0 px-2.5 text-xs text-ink-muted hover:text-ink-2"
            @click="shown = !shown"
        >{{ shown ? $t('settings.llms.form.hide') : $t('settings.llms.form.show') }}</button>
    </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'

defineOptions({ inheritAttrs: false })
defineProps<{ modelValue?: string | null }>()
defineEmits<{ 'update:modelValue': [value: string] }>()

const shown = ref(false)
</script>
