<template>
  <div class="doc-editor h-full flex flex-col bg-white dark:bg-gray-900">
    <!-- Editor toolbar -->
    <div class="flex-shrink-0 flex items-center gap-1 px-4 py-2 border-b border-gray-100 dark:border-gray-800">
      <template v-if="editor">
        <button
          v-for="btn in toolbarButtons"
          :key="btn.title"
          :title="btn.title"
          class="p-1.5 rounded text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
          :class="{ 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100': btn.isActive() }"
          @mousedown.prevent="btn.run()"
        >
          <Icon :name="btn.icon" class="w-4 h-4" />
        </button>
      </template>

      <div class="ms-auto flex items-center gap-1.5">
        <span v-if="saveError" class="text-xs text-red-500 max-w-xs truncate" :title="saveError">{{ saveError }}</span>

        <!-- Export actions (moved here from the top bar) -->
        <button
          :title="$t('docViewer.exportMarkdown')"
          class="flex items-center gap-1 px-2 py-1.5 rounded text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
          @mousedown.prevent="exportMarkdown"
        >
          <Icon name="heroicons:arrow-down-tray" class="w-3.5 h-3.5" />
          <span class="text-xs font-medium">.md</span>
        </button>
        <button
          :title="$t('docViewer.exportPdf')"
          class="flex items-center gap-1 px-2 py-1.5 rounded text-gray-500 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
          @mousedown.prevent="exportPdf"
        >
          <Icon name="heroicons:document-arrow-down" class="w-3.5 h-3.5" />
          <span class="text-xs font-medium">{{ $t('docViewer.pdf') }}</span>
        </button>

        <span class="mx-0.5 h-4 w-px bg-gray-200 dark:bg-gray-700"></span>

        <button
          class="px-3 py-1.5 text-xs font-medium text-white bg-blue-600 rounded-md hover:bg-blue-700 disabled:opacity-50 transition-colors flex items-center gap-1.5"
          :disabled="isSaving"
          @click="save"
        >
          <Spinner v-if="isSaving" class="w-3 h-3" />
          {{ $t('docEditor.save') }}
        </button>
      </div>
    </div>

    <!-- Editor content -->
    <div class="flex-1 min-h-0 overflow-y-auto">
      <EditorContent :editor="editor" class="bow-doc-editor" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, shallowRef, computed, watch } from 'vue'
import { Editor, EditorContent, VueNodeViewRenderer } from '@tiptap/vue-3'
import StarterKit from '@tiptap/starter-kit'
import CodeBlock from '@tiptap/extension-code-block'
import Table from '@tiptap/extension-table'
import TableRow from '@tiptap/extension-table-row'
import TableCell from '@tiptap/extension-table-cell'
import TableHeader from '@tiptap/extension-table-header'
import { Node, mergeAttributes } from '@tiptap/core'
import { Markdown } from 'tiptap-markdown'
import DocVizNodeView from '~/components/dashboard/DocVizNodeView.vue'
import DocCodeBlockNodeView from '~/components/dashboard/DocCodeBlockNodeView.vue'
import { detectDocDir } from '~/utils/docDirection'

interface DocViz {
  id: string
  title?: string
  view?: any
  rows?: any[]
  columns?: any[]
  dataModel?: any
  stepStatus?: string
}

const props = defineProps<{
  markdown: string
  visualizations?: DocViz[]
  title?: string
}>()

const emit = defineEmits<{
  (e: 'save', markdown: string): void
  (e: 'cancel'): void
  (e: 'export-pdf'): void
}>()

const isSaving = ref(false)
const saveError = ref('')

// Exposed so the parent can toggle the saving state / surface API errors, and
// so it can tell whether the PDF it is about to render (the SAVED document)
// still matches what the author is looking at.
defineExpose({
  setSaving(v: boolean) { isSaving.value = v },
  setError(msg: string) { saveError.value = msg },
  hasUnsavedChanges: () => isDirty.value,
})

const vizMap = computed(() => {
  const m = new Map<string, DocViz>()
  for (const v of props.visualizations || []) m.set(String(v.id).toLowerCase(), v)
  return m
})

/**
 * VizEmbed — atom block node for {{viz:<uuid>}} placeholders.
 * Loading: markdown is pre-processed so placeholders become <viz-embed> tags
 * (fence-aware), which parseHTML picks up. Saving: the markdown serializer
 * writes the placeholder back, so the round-trip is exact.
 */
const VizEmbed = Node.create({
  name: 'vizEmbed',
  group: 'block',
  atom: true,
  selectable: true,
  draggable: true,

  addAttributes() {
    return { vizId: { default: null, parseHTML: (el: HTMLElement) => el.getAttribute('data-viz-id') } }
  },
  parseHTML() {
    return [{ tag: 'viz-embed[data-viz-id]' }]
  },
  renderHTML({ HTMLAttributes }) {
    return ['viz-embed', mergeAttributes({ 'data-viz-id': HTMLAttributes.vizId })]
  },
  addNodeView() {
    return VueNodeViewRenderer(DocVizNodeView)
  },
  addStorage() {
    return {
      markdown: {
        serialize(state: any, node: any) {
          state.write(`{{viz:${node.attrs.vizId}}}`)
          state.closeBlock(node)
        },
      },
    }
  },
})

/**
 * Code block with a Vue node view: ```mermaid fences render as live diagrams
 * (matching DocViewer), the source appearing only while the caret is inside.
 * Other fences keep the default <pre><code> rendering. The node keeps its
 * `codeBlock` name and `language` attr, so the markdown round-trip is exact.
 */
const DocCodeBlock = CodeBlock.extend({
  addNodeView() {
    return VueNodeViewRenderer(DocCodeBlockNodeView)
  },
})

const FENCE_RE = /^\s*(```|~~~)/
const VIZ_RE = /^\s*\{\{\s*viz:\s*([0-9a-fA-F-]{8,64})\s*\}\}\s*$/

/** Replace whole-line viz placeholders with <viz-embed> tags, skipping code fences. */
function preprocessForEditor(markdown: string): string {
  const lines = (markdown || '').split('\n')
  const out: string[] = []
  let fenceMarker: string | null = null
  for (const line of lines) {
    const fence = line.match(FENCE_RE)
    if (fence) {
      if (fenceMarker === null) fenceMarker = fence[1]
      else if (fence[1] === fenceMarker) fenceMarker = null
      out.push(line)
      continue
    }
    if (fenceMarker === null) {
      const m = line.match(VIZ_RE)
      if (m) {
        out.push(`<viz-embed data-viz-id="${m[1].toLowerCase()}"></viz-embed>`)
        continue
      }
    }
    out.push(line)
  }
  return out.join('\n')
}

const editor = shallowRef<Editor>()

// Set by the editor's own update event, not by comparing markdown: TipTap
// re-serializes a document it merely loaded (spacing, escapes), so a text
// comparison calls an untouched document dirty.
const isDirty = ref(false)
// A save round-trips through the parent and comes back as a new version, which
// re-keys this component — but reset here too rather than depend on that.
watch(() => props.markdown, () => { isDirty.value = false })

function editorDir(text: string): 'rtl' | 'ltr' {
  if (text.trim()) return detectDocDir(text)
  return document.documentElement.getAttribute('dir') === 'rtl' ? 'rtl' : 'ltr'
}

onMounted(() => {
  editor.value = new Editor({
    content: preprocessForEditor(props.markdown),
    extensions: [
      StarterKit.configure({ codeBlock: false }),
      DocCodeBlock,
      Table.configure({ resizable: false }),
      TableRow,
      TableCell,
      TableHeader,
      VizEmbed,
      Markdown.configure({
        html: true,           // needed so <viz-embed> pre-processed tags parse
        tightLists: true,
        linkify: true,
        breaks: false,
        transformPastedText: true,
      }),
    ],
    editorProps: {
      // Direction inferred from the doc content (Hebrew/Arabic → RTL), not the
      // UI locale — a Hebrew doc edited by an English-UI user stays RTL. An
      // explicit dir (never dir="auto") keeps the caret placed correctly.
      // Re-evaluated on every edit (it used to be frozen at mount, so typing
      // Hebrew into a new doc stayed LTR); an empty doc follows the UI.
      attributes: (state: any) => ({ class: 'focus:outline-none', dir: editorDir(state.doc.textContent) }),
    },
    onUpdate: () => { isDirty.value = true },
  })
  // Provide viz data to node views via editor storage
  ;(editor.value.storage as any).docVizMap = vizMap
})

onBeforeUnmount(() => {
  editor.value?.destroy()
})

function currentMarkdown(): string {
  if (!editor.value) return props.markdown
  return (editor.value.storage as any).markdown.getMarkdown()
}

function save() {
  if (!editor.value) return
  saveError.value = ''
  emit('save', currentMarkdown())
}

// Download the current (possibly unsaved) editor content as a .md file.
function exportMarkdown() {
  const title = props.title || 'document'
  const blob = new Blob([currentMarkdown()], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${title.replace(/[^\w\d֐-׿؀-ۿ -]+/g, '').trim() || 'document'}.md`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

// PDF is rendered server-side from the saved document (the same headless
// Chromium every other artifact exports through), so the parent owns it.
function exportPdf() {
  emit('export-pdf')
}

const toolbarButtons = computed(() => {
  const e = editor.value
  if (!e) return []
  return [
    { title: 'Heading 2', icon: 'heroicons:h2', isActive: () => e.isActive('heading', { level: 2 }), run: () => e.chain().focus().toggleHeading({ level: 2 }).run() },
    { title: 'Heading 3', icon: 'heroicons:h3', isActive: () => e.isActive('heading', { level: 3 }), run: () => e.chain().focus().toggleHeading({ level: 3 }).run() },
    { title: 'Bold', icon: 'heroicons:bold', isActive: () => e.isActive('bold'), run: () => e.chain().focus().toggleBold().run() },
    { title: 'Italic', icon: 'heroicons:italic', isActive: () => e.isActive('italic'), run: () => e.chain().focus().toggleItalic().run() },
    { title: 'Bullet list', icon: 'heroicons:list-bullet', isActive: () => e.isActive('bulletList'), run: () => e.chain().focus().toggleBulletList().run() },
    { title: 'Ordered list', icon: 'heroicons:numbered-list', isActive: () => e.isActive('orderedList'), run: () => e.chain().focus().toggleOrderedList().run() },
    { title: 'Blockquote', icon: 'heroicons:chat-bubble-bottom-center-text', isActive: () => e.isActive('blockquote'), run: () => e.chain().focus().toggleBlockquote().run() },
    { title: 'Code block', icon: 'heroicons:code-bracket', isActive: () => e.isActive('codeBlock'), run: () => e.chain().focus().toggleCodeBlock().run() },
  ]
})
</script>

<style scoped>
/* Dark overrides are written `.dark .bow-doc… :deep(el)`: `.dark` (on <html>)
   is just an ancestor and the scope attribute lands on the component class,
   so each one outranks its light rule. Never `:global(.dark) .x`: Vue drops
   everything after the :global() and the rule becomes a bare `.dark {…}`
   that styles <html> instead (tests/unit/darkSelectorsScoped.mjs). */
.bow-doc-editor {
  max-width: 46rem;
  margin: 0 auto;
  padding: 3rem 1.5rem 5rem;
}
.bow-doc-editor :deep(.ProseMirror) {
  font-size: 0.8125rem; /* 13px — match DocViewer's compact document-scale body text */
  line-height: 1.65;
  color: rgb(var(--color-gray-700, 55 65 81));
  min-height: 50vh;
}
.dark .bow-doc-editor :deep(.ProseMirror) { color: rgb(209 213 219); }

.bow-doc-editor :deep(h1) { font-size: 1.5rem; font-weight: 700; letter-spacing: -0.02em; margin: 0 0 1.25rem; color: rgb(var(--color-gray-900, 17 24 39)); }
.bow-doc-editor :deep(h2) { font-size: 1.125rem; font-weight: 600; margin: 2rem 0 0.625rem; padding-bottom: 0.375rem; border-bottom: 1px solid rgb(243 244 246); color: rgb(var(--color-gray-900, 17 24 39)); }
.bow-doc-editor :deep(h3) { font-size: 1rem; font-weight: 600; margin: 1.5rem 0 0.5rem; color: rgb(var(--color-gray-800, 31 41 55)); }
.dark .bow-doc-editor :deep(h1),
.dark .bow-doc-editor :deep(h2) { color: rgb(243 244 246); border-color: rgb(var(--color-gray-800, 31 41 55)); }
.dark .bow-doc-editor :deep(h3) { color: rgb(229 231 235); }

.bow-doc-editor :deep(p) { margin: 0.75rem 0; }
.bow-doc-editor :deep(ul), .bow-doc-editor :deep(ol) { margin: 0.75rem 0; padding-inline-start: 1.5rem; }
.bow-doc-editor :deep(ul) { list-style: disc; }
.bow-doc-editor :deep(ol) { list-style: decimal; }
.bow-doc-editor :deep(blockquote) { margin: 1.25rem 0; padding-inline-start: 1rem; border-inline-start: 3px solid rgb(229 231 235); color: rgb(107 114 128); font-style: italic; }
.bow-doc-editor :deep(pre) { margin: 1.25rem 0; padding: 1rem; background: rgb(249 250 251); border: 1px solid rgb(243 244 246); border-radius: 0.5rem; font-size: 0.8125rem; overflow-x: auto; }
.dark .bow-doc-editor :deep(pre) { background: rgb(var(--color-gray-900, 17 24 39)); border-color: rgb(var(--color-gray-800, 31 41 55)); }
.bow-doc-editor :deep(code) { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.8125rem; }

.bow-doc-editor :deep(table) { width: 100%; margin: 1.25rem 0; border-collapse: collapse; font-size: 0.875rem; }
.bow-doc-editor :deep(th) { text-align: start; font-weight: 600; padding: 0.5rem 0.75rem; border-bottom: 2px solid rgb(229 231 235); }
.bow-doc-editor :deep(td) { padding: 0.5rem 0.75rem; border-bottom: 1px solid rgb(243 244 246); }
.dark .bow-doc-editor :deep(th) { border-color: rgb(var(--color-gray-700, 55 65 81)); }
.dark .bow-doc-editor :deep(td) { border-color: rgb(var(--color-gray-800, 31 41 55)); }

/* Selected atom node outline */
.bow-doc-editor :deep(.ProseMirror-selectednode) { outline: 2px solid rgb(147 197 253); border-radius: 0.5rem; }
</style>
