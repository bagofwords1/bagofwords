// HTML written inside a chat answer, note or trace. markstream passes it to the
// page as is, so it is cleaned here first: text formatting, lists, tables,
// images and links stay; scripts, handlers, frames, form controls and anything
// that could cover the page go. Registered for every <MarkdownRender> in
// plugins/markdown-mermaid-png.ts.
import { computed, defineComponent, h, type Component, type PropType } from 'vue'
import DOMPurify, { type Config, type DOMPurify as Purifier } from 'dompurify'
import { HtmlBlockNode, HtmlInlineNode, LinkNode, VmrContainerNode } from 'markstream-vue'
import { FIGURE_TAGS } from '../composables/useCitations'

const CONFIG: Config = {
  ALLOWED_TAGS: [
    'a', 'abbr', 'b', 'bdi', 'bdo', 'blockquote', 'br', 'caption', 'center', 'cite', 'code', 'col', 'colgroup',
    'dd', 'del', 'details', 'dfn', 'div', 'dl', 'dt', 'em', 'figcaption', 'figure', 'font', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'hr', 'i', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's', 'samp', 'small', 'span', 'strike', 'strong',
    'sub', 'summary', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'time', 'tr', 'u', 'ul', 'var', 'wbr',
    // The figures useCitations places in an answer (ChatFigure, ChatFileFigure).
    ...FIGURE_TAGS,
  ],
  // No class, id or name: the app's own utility classes could float an element
  // over the page as well as an inline style can.
  ALLOWED_ATTR: [
    'align', 'alt', 'cite', 'color', 'colspan', 'datetime', 'dir', 'height', 'href', 'lang', 'open', 'reversed', 'rowspan',
    'scope', 'span', 'src', 'start', 'style', 'title', 'valign', 'width',
    'source', 'number', 'page', 'highlight',
  ],
  ALLOW_ARIA_ATTR: false,
  ALLOW_DATA_ATTR: false,
}

// Inline styles a formatted answer uses. Nothing that positions or loads.
const STYLE_PROPS = new Set([
  'color', 'background-color', 'font-size', 'font-style', 'font-weight', 'text-align', 'text-decoration', 'text-decoration-line',
  'vertical-align', 'white-space', 'direction', 'width', 'max-width',
])

let purifier: Purifier | null = null

function getPurifier(): Purifier {
  if (purifier) return purifier
  // An instance of its own: hooks on the shared one would reach every other caller.
  purifier = DOMPurify(window)
  purifier.addHook('afterSanitizeAttributes', (node) => {
    const style = (node as HTMLElement).style
    if (style?.length) {
      for (const prop of Array.from(style)) {
        if (!STYLE_PROPS.has(prop) || /url\s*\(/i.test(style.getPropertyValue(prop))) style.removeProperty(prop)
      }
      if (!style.length) node.removeAttribute('style')
    }
    // Like markdown links: leave the conversation open.
    if (node.nodeName === 'A' && node.hasAttribute('href')) {
      node.setAttribute('target', '_blank')
      node.setAttribute('rel', 'noopener noreferrer')
    }
  })
  return purifier
}

export function sanitizeChatHtml(html: unknown): string {
  if (!html || typeof window === 'undefined') return ''
  return getPurifier().sanitize(String(html), CONFIG)
}

/** The library's own node component, given cleaned HTML. A node's `attrs` are
    written in the answer too (an opening tag's, or a `:::` container's JSON) and
    the library copies them onto its wrapper, so they are dropped. */
function cleaned(name: string, inner: Component) {
  return defineComponent({
    name,
    inheritAttrs: false,
    props: { node: { type: Object as PropType<Record<string, any>>, required: true } },
    setup(props, { attrs }) {
      const node = computed(() => {
        const { attrs: _attrs, content, ...rest } = props.node
        return content === undefined ? rest : { ...rest, content: sanitizeChatHtml(content) }
      })
      return () => h(inner, { ...attrs, node: node.value })
    },
  })
}

/** The library's link. A target the browser would run instead of open is shown
    as its text. */
export const ChatSafeLink = defineComponent({
  name: 'ChatSafeLink',
  inheritAttrs: false,
  props: { node: { type: Object as PropType<any>, required: true } },
  setup(props, { attrs }) {
    return () => {
      const { attrs: _attrs, ...node } = props.node
      return getPurifier().isValidAttribute('a', 'href', String(node.href ?? ''))
        ? h(LinkNode, { ...attrs, node })
        : h('span', String(node.text ?? ''))
    }
  },
})

/** For setCustomComponents: every node that puts raw HTML or attributes on the page. */
export const chatHtmlComponents = {
  html_block: cleaned('ChatHtmlBlock', HtmlBlockNode),
  html_inline: cleaned('ChatHtmlInline', HtmlInlineNode),
  vmr_container: cleaned('ChatContainer', VmrContainerNode),
}
