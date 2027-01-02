// Show chat text as written. markstream-vue's renderer turns on markdown-it's
// `typographer`, which curls straight quotes and rewrites (c), ... and --. An
// answer that contains JSON, a filter or a command line then reads, and copies,
// as something that no longer works.
import { registerMarkdownPlugin } from 'markstream-vue'
import { plainQuotesPlugin } from '~/utils/markdownPlainQuotes'

let registered = false

export default defineNuxtPlugin(() => {
  if (registered) return
  registered = true
  registerMarkdownPlugin(plainQuotesPlugin)
})
