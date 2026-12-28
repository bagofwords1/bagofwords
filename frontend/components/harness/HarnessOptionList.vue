<template>
    <!-- The harnesses a conversation can run with: the one that applies when
         nothing is picked, the others, and "New harness". Shared by the
         toolbar's setup menu and the composer's compact "more" menu. -->
    <div>
        <!-- The harness that applies when nothing is picked, by name.
             Choosing it clears the pick. -->
        <div class="flex items-stretch rounded-md hover:bg-surface-subtle">
            <button
                type="button"
                role="menuitemradio"
                :aria-checked="onDefault"
                data-testid="harness-option-default"
                class="flex-1 min-w-0 flex items-start gap-2 px-2 py-1.5 text-start"
                @click="emit('choose', '')"
            >
                <Icon name="heroicons-check" class="w-4 h-4 mt-0.5 flex-shrink-0 text-ink" :class="{ invisible: !onDefault }" />
                <span class="min-w-0">
                    <span class="flex items-center gap-1.5">
                        <span class="text-xs font-medium text-ink truncate">{{ defaultName }}</span>
                        <UBadge color="gray" variant="subtle" size="xs" class="shrink-0">{{ $t('harnesses.defaultBadge') }}</UBadge>
                    </span>
                    <span v-if="automatic?.description" class="block text-2xs text-ink-muted truncate">{{ automatic.description }}</span>
                </span>
            </button>
            <UTooltip v-if="defaultOption?.can_manage" :text="$t('harnesses.quick.edit')" :popper="{ strategy: 'fixed', placement: 'top' }">
                <button
                    type="button"
                    :data-testid="`harness-edit-${defaultOption.id}`"
                    :aria-label="$t('harnesses.quick.editNamed', { name: defaultOption.name })"
                    class="h-full px-2 text-ink-muted hover:text-ink rounded-md"
                    @click="emit('edit', defaultOption.id)"
                >
                    <Icon name="heroicons-cog-6-tooth" class="w-4 h-4" />
                </button>
            </UTooltip>
        </div>
        <div v-for="option in others" :key="option.id" class="flex items-stretch rounded-md hover:bg-surface-subtle">
            <button
                type="button"
                role="menuitemradio"
                :aria-checked="modelValue === option.id"
                :data-testid="`harness-option-${option.id}`"
                class="flex-1 min-w-0 flex items-start gap-2 px-2 py-1.5 text-start"
                @click="emit('choose', option.id)"
            >
                <Icon name="heroicons-check" class="w-4 h-4 mt-0.5 flex-shrink-0 text-ink" :class="{ invisible: modelValue !== option.id }" />
                <span class="min-w-0">
                    <span class="block text-xs font-medium text-ink truncate">{{ option.name }}</span>
                    <span v-if="option.description" class="block text-2xs text-ink-muted truncate">{{ option.description }}</span>
                </span>
            </button>
            <!-- Whoever can edit it opens it from the cog. -->
            <UTooltip v-if="option.can_manage" :text="$t('harnesses.quick.edit')" :popper="{ strategy: 'fixed', placement: 'top' }">
                <button
                    type="button"
                    :data-testid="`harness-edit-${option.id}`"
                    :aria-label="$t('harnesses.quick.editNamed', { name: option.name })"
                    class="h-full px-2 text-ink-muted hover:text-ink rounded-md"
                    @click="emit('edit', option.id)"
                >
                    <Icon name="heroicons-cog-6-tooth" class="w-4 h-4" />
                </button>
            </UTooltip>
        </div>
        <button
            v-if="canCreate"
            type="button"
            data-testid="harness-option-new"
            class="w-full flex items-center gap-2 px-2 py-1.5 mt-1 border-t border-line-subtle rounded-none text-start text-xs text-ink-2 hover:text-ink hover:bg-surface-subtle"
            @click="emit('edit', '')"
        >
            <Icon name="heroicons-plus" class="w-4 h-4 flex-shrink-0" />
            {{ $t('harnesses.new') }}
        </button>
    </div>
</template>

<script setup lang="ts">
export interface HarnessOption { id: string; name: string; description?: string | null; scope: string; is_default: boolean; can_manage?: boolean }

// Presentational: the parent loads the list and owns the pick.
defineProps<{
    modelValue: string
    automatic: HarnessOption | null
    defaultName: string
    defaultOption: HarnessOption | null
    others: HarnessOption[]
    onDefault: boolean
    canCreate: boolean
}>()
const emit = defineEmits<{ (e: 'choose', id: string): void; (e: 'edit', id: string): void }>()
</script>
