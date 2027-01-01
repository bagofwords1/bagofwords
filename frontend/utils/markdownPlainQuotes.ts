/** Turns markdown-it's typographic replacements off (see plugins/markdown-plain-quotes.ts). */
export const plainQuotesPlugin = (md: { set: (options: { typographer: boolean }) => unknown }) => {
  md.set({ typographer: false })
}
