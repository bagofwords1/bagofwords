<template>
  <!-- The in-progress twin of "Thought for Ns". It is real text, so it takes
       the font size, line height and locale of the header it sits in; only the
       trailing dots and the shimmer are decoration. -->
  <span class="thinking-label" role="status" dir="auto" data-testid="thinking-label">{{ label }}</span>
</template>

<script setup lang="ts">
defineProps<{ label: string }>()
</script>

<style scoped>
.thinking-label {
  font: inherit;
  color: inherit;
}
.thinking-label::after {
  content: '...';
  animation: thinking-label-dots 1s step-end infinite;
}
@keyframes thinking-label-dots {
  0% { content: '.'; }
  33% { content: '..'; }
  66% { content: '...'; }
}
@supports ((background-clip: text) or (-webkit-background-clip: text)) {
  .thinking-label {
    background-color: rgb(var(--bow-ink-muted-rgb));
    background-image: linear-gradient(100deg,
      rgb(var(--bow-ink-muted-rgb)) 20%,
      rgb(var(--bow-ink-subtle-rgb)) 44%,
      rgb(var(--bow-ink-subtle-rgb)) 56%,
      rgb(var(--bow-ink-muted-rgb)) 80%);
    background-size: 200% 100%;
    background-clip: text;
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    animation: bow-shimmer 2.2s linear infinite;
  }
}
@media (prefers-reduced-motion: reduce) {
  .thinking-label,
  .thinking-label::after {
    animation: none;
  }
}
</style>
