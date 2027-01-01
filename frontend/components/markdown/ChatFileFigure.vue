<template>
  <figure
    v-if="source?.file"
    class="pf pf-file"
    :data-kind="source.file.kind"
    :data-page="page || undefined"
    data-testid="chat-file-figure"
  >
    <!-- The page itself: the same viewer the read_file card opens, at the
         cited page. Where the reader cannot load files (the shared link), a
         plain stand-in names the file and the page instead. -->
    <FilePreview
      v-if="canView"
      :kind="(source.file.kind as 'pdf' | 'image' | 'model')"
      :file-id="source.file.fileId"
      :image-file-ids="source.file.imageFileIds"
      :target-page="page"
      :pages-total="source.file.pagesTotal"
      :name="source.file.name"
      :can-expand="false"
      whole-page
    />
    <div v-else class="pf-file-stub" data-testid="chat-file-figure-stub">
      <Icon name="heroicons:document-text" class="h-5 w-5 shrink-0 text-ink-muted" />
      <span class="min-w-0 truncate"><bdi>{{ source.file.name || t('figure.untitled') }}</bdi></span>
    </div>

    <figcaption class="pf-cap">
      <span class="pf-cap-text">
        <span class="pf-label nums">{{ t('figure.caption', { n: number }) }}</span>
        <bdi class="pf-title">{{ source.file.name || t('figure.untitled') }}</bdi><span v-if="page" class="pf-detail">, <span class="nums">{{ t('figure.page', { page }) }}</span></span>.
      </span>
      <span v-if="ctx?.open && canView" class="pf-actions">
        <button type="button" class="pf-link" data-testid="chat-file-figure-open" @click="ctx.open(source, page)">{{ t('figure.openFile') }} <span class="inline-block rtl-flip" aria-hidden="true">↗</span></button>
      </span>
    </figcaption>
  </figure>
</template>

<script setup lang="ts">
/**
 * A page of a file placed in an answer: `{{show:<file id> page="N"}}`,
 * rewritten by useCitations into `<bow-file-figure source="<block id>"
 * number="n" page="N">`, a markstream custom node. It reuses what the
 * read_file card shows (FilePreview: the browser's PDF viewer at a page, or
 * the page images), with the paper caption ChatFigure uses, and opens the
 * document in the side panel at the same page.
 */
import { computed, inject } from 'vue'
import FilePreview from '~/components/FilePreview.vue'
import { FIGURE_CONTEXT } from '~/composables/figureModel'
import { isViewableFileKind } from '~/composables/useCitations'

defineOptions({ inheritAttrs: false })
const props = defineProps<{ node: any }>()
const { t } = useI18n()
const ctx = inject(FIGURE_CONTEXT, null)

const attr = (k: string) => String((props.node?.attrs || []).find((a: [string, string]) => a[0] === k)?.[1] ?? '')
const source = computed(() => ctx?.resolve(attr('source')) || null)
const number = computed(() => Number(attr('number')) || 1)
const page = computed<number | null>(() => {
  const n = Number(attr('page'))
  return Number.isInteger(n) && n > 0 ? n : (source.value?.file?.targetPage || null)
})
// File previews authorize as the signed-in reader; a shared link has none.
const canView = computed(() => !!ctx?.canViewFiles
  && isViewableFileKind(source.value?.file?.kind)
  && !!source.value?.file?.fileId)
</script>

<style scoped>
/* Same paper frame as ChatFigure: no box, caption below. */
.pf { position: relative; margin: 2.25em 0; }
.pf-file-stub {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  padding: 0.875rem 1rem;
  border: 1px solid rgb(var(--bow-line-rgb));
  border-radius: 0.5rem;
  color: rgb(var(--bow-ink-2-rgb));
  font-size: var(--bow-chat-font-size-2);
}
.pf-cap {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.25rem 1rem;
  margin-top: 0.875rem;
  font-size: var(--bow-chat-font-size-3);
  line-height: 1.5;
  color: rgb(var(--bow-ink-muted-rgb));
}
.pf-cap-text { flex: 1 1 22rem; min-width: 0; }
.pf-label { font-weight: 600; color: rgb(var(--bow-ink-2-rgb)); margin-inline-end: 0.3em; }
.pf-title { color: rgb(var(--bow-ink-2-rgb)); }
.pf-actions { margin-inline-start: auto; display: inline-flex; align-items: baseline; gap: 0.5rem; white-space: nowrap; opacity: 0; transition: opacity 180ms ease; }
.pf:hover .pf-actions, .pf:focus-within .pf-actions { opacity: 1; }
@media (hover: none) { .pf-actions { opacity: 1; } }
.pf-link { color: rgb(var(--bow-ink-muted-rgb)); font-size: var(--bow-chat-font-size-3); text-decoration: underline; text-decoration-color: transparent; text-underline-offset: 3px; transition: color 120ms ease, text-decoration-color 120ms ease; }
.pf-link:hover { color: rgb(var(--bow-ink-rgb)); text-decoration-color: currentColor; }
</style>
