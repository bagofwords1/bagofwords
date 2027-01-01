// Every markstream-vue renderer (chat replies, shared conversations, notes)
// draws ```mermaid fences through ChatMermaidBlock, so its Export button
// downloads a PNG like doc diagrams do. Links go through ChatLink, which draws
// citation links (`#cite-…`, see composables/useCitations.ts) as source chips
// and hands every other link to the library's own renderer. HTML written in the
// markdown is cleaned first (utils/chatHtml.ts). One call registers them all:
// setCustomComponents replaces the whole map. Mermaid itself runs in strict mode.
import { setCustomComponents, setMermaidLoader } from 'markstream-vue'
import ChatMermaidBlock from '~/components/markdown/ChatMermaidBlock.vue'
import ChatLink from '~/components/markdown/ChatLink.vue'
import ChatTable from '~/components/markdown/ChatTable.vue'
import ChatFigure from '~/components/markdown/ChatFigure.vue'
import ChatFileFigure from '~/components/markdown/ChatFileFigure.vue'
import { chatHtmlComponents } from '~/utils/chatHtml'
import { loadStrictMermaid } from '~/utils/mermaidExport'

let registered = false

export default defineNuxtPlugin(() => {
  if (registered) return
  registered = true
  setMermaidLoader(loadStrictMermaid)
  setCustomComponents({ mermaid: ChatMermaidBlock, link: ChatLink, table: ChatTable, 'bow-figure': ChatFigure, 'bow-file-figure': ChatFileFigure, ...chatHtmlComponents })
})
