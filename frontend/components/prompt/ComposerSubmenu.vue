<template>
    <!-- The list a row of the composer's compact "more" menu opens. Beside the
         menu on a pointer device (side = 'end'), in place on a phone or where
         there is no room beside it (side = 'inline').

         The fly-out is `fixed`, placed against the row's wrapper (the nearest
         [data-submenu-anchor]): the chat column clips its overflow, and beside
         the right pane the menu is nearly as wide as the column. It stays a
         DOM child of that wrapper, so moving the pointer from the row onto it
         never leaves the row. It lines up with the row's bottom edge and grows
         upwards, because the menu is a dropup. -->
    <div v-if="side === 'inline'" :class="inlineClass">
        <slot />
    </div>
    <div v-else ref="flyoutRef" role="menu" class="fixed z-popover w-64 ps-2" :style="position">
        <div class="overflow-y-auto rounded-lg border border-line bg-surface-elevated shadow-lg text-xs text-start" :class="flyoutClass" :style="{ maxHeight }">
            <slot />
        </div>
    </div>
</template>

<script setup lang="ts">
export type SubmenuSide = 'inline' | 'end'

const props = withDefaults(defineProps<{ side?: SubmenuSide, inlineClass?: string, flyoutClass?: string }>(), {
    side: 'inline',
    inlineClass: 'ps-4 pb-1 text-xs',
    flyoutClass: 'p-1',
})

const flyoutRef = ref<HTMLElement | null>(null)
// Hidden until placed, so it never paints at the viewport's corner first.
const position = ref<Record<string, string>>({ visibility: 'hidden' })
const maxHeight = ref('60vh')

function place() {
    const el = flyoutRef.value
    const anchor = el?.closest('[data-submenu-anchor]')
    if (!el || !anchor) return
    const rect = anchor.getBoundingClientRect()
    const rtl = getComputedStyle(el).direction === 'rtl'
    position.value = {
        bottom: `${Math.max(window.innerHeight - rect.bottom, 8)}px`,
        ...(rtl ? { right: `${window.innerWidth - rect.left}px` } : { left: `${rect.right}px` }),
    }
    // Never taller than the space above the row's bottom edge.
    maxHeight.value = `${Math.max(Math.min(rect.bottom - 8, window.innerHeight * 0.6), 120)}px`
}

onMounted(() => {
    if (props.side === 'inline') return
    place()
    window.addEventListener('resize', place)
})
watch(() => props.side, () => nextTick(place))
onBeforeUnmount(() => window.removeEventListener('resize', place))
</script>
