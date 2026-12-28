<template>
    <!-- Points at where the row's list opens: down when it expands in place,
         sideways when it flies out beside the menu (rtl.css mirrors that one
         under RTL). -->
    <Icon
        :name="side === 'inline' ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
        class="w-4 h-4 flex-shrink-0 text-ink-muted transition-transform"
        :class="{ 'rotate-180': side === 'inline' && expanded }"
    />
</template>

<script setup lang="ts">
import type { SubmenuSide } from '~/components/prompt/ComposerSubmenu.vue'

withDefaults(defineProps<{ side?: SubmenuSide, expanded?: boolean }>(), { side: 'inline', expanded: false })
</script>
