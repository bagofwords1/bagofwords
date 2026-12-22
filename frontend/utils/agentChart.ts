// Org-chart model and layout for the agents page (/agents/chart).
//
// Everything here is pure: folders and agents in, positioned nodes and links
// out. Rendering, animation and the camera live in components/agents/.
//
// Layout: folders fan out horizontally under their parent, while the agents
// filed directly in a folder hang beneath it in a vertical stack. A folder can
// hold dozens of agents, and giving each its own column would make the chart
// far wider than any screen.

export type ChartFolder = { id: string; name: string; parent_id?: string | null; limited_access?: boolean; is_public?: boolean }
export type ChartAgent = { id: string; name: string; folder_id?: string | null; [key: string]: any }

export type ChartNode = {
  id: string
  /** `group` gathers the agents that sit outside any folder. */
  kind: 'root' | 'folder' | 'group' | 'agent'
  name: string
  depth: number
  parent: string | null
  folder?: ChartFolder
  agent?: ChartAgent
  folders: ChartNode[]
  agents: ChartNode[]
  /** Everything beneath this node, at any depth. */
  totalAgents: number
  totalFolders: number
  /** Index of the top-level folder this node belongs to; -1 at the root. */
  branch: number
}

export type PlacedNode = { id: string; kind: ChartNode['kind'] | 'more'; node: ChartNode; x: number; y: number; w: number; h: number; hidden?: number }
/** `drop` enters the child from above; `hang` runs down a trunk and in from the side. */
export type ChartLink = { id: string; from: string; to: string; kind: 'drop' | 'hang'; lone: boolean }
export type ChartLayout = { nodes: PlacedNode[]; links: ChartLink[] }

export const ROOT_ID = 'root'
export const LOOSE_ID = 'loose'
/** Fewer agents than this outside any folder stay on the chart as they are. */
const LOOSE_MIN = 4
/** The chart never opens smaller than this; text stays legible. */
export const OPENING_ZOOM = 0.66
export const CARD = {
  root: { w: 256, h: 64 },
  folder: { w: 232, h: 60 },
  group: { w: 232, h: 60 },
  agent: { w: 216, h: 52 },
  more: { w: 216, h: 32 },
} as const
/** Trunk of a hanging stack, measured from the inline start of its cards. */
const TRUNK = 20
/** Where a lone stack's trunk leaves its folder, from the folder's inline start. */
const LONE_PORT = 28
const GAP = { level: 56, stack: 12, sibling: 28, loneTop: 20 }
/** Agents shown per folder before the rest fold into a "show more" card. */
const STACK_PREVIEW = 6
const STACK_COLUMN = 8

export const folderKey = (id: string) => `folder:${id}`
export const agentKey = (id: string) => `agent:${id}`

export function buildAgentChart(folders: ChartFolder[], agents: ChartAgent[], rootName: string, locale?: string, looseName = ''): { root: ChartNode; byId: Map<string, ChartNode> } {
  const make = (id: string, kind: ChartNode['kind'], name: string): ChartNode =>
    ({ id, kind, name, depth: 0, parent: null, folders: [], agents: [], totalAgents: 0, totalFolders: 0, branch: -1 })
  const root = make(ROOT_ID, 'root', rootName)
  const byId = new Map<string, ChartNode>([[ROOT_ID, root]])
  for (const folder of folders) byId.set(folderKey(folder.id), { ...make(folderKey(folder.id), 'folder', folder.name), folder })
  // A parent the caller cannot see is not in the list: its children surface at
  // the root, as they do in the tree.
  const parentOf = (id?: string | null) => (id && byId.get(folderKey(id))) || root
  for (const folder of folders) parentOf(folder.parent_id).folders.push(byId.get(folderKey(folder.id))!)
  for (const agent of agents) {
    const node = { ...make(agentKey(agent.id), 'agent', agent.name), agent }
    byId.set(node.id, node)
    parentOf(agent.folder_id).agents.push(node)
  }
  const byName = (a: ChartNode, b: ChartNode) => (a.name || '').localeCompare(b.name || '', locale, { sensitivity: 'base' })
  const visit = (node: ChartNode) => {
    node.folders.sort(byName)
    node.agents.sort(byName)
    node.totalAgents = node.agents.length
    node.totalFolders = node.folders.length
    node.folders.forEach((child, i) => {
      child.parent = node.id
      child.depth = node.depth + 1
      child.branch = node.depth === 0 ? i : node.branch
      visit(child)
      node.totalAgents += child.totalAgents
      node.totalFolders += child.totalFolders
    })
    for (const child of node.agents) {
      child.parent = node.id
      child.depth = node.depth + 1
      child.branch = node.branch
    }
  }
  visit(root)
  // Folders are the chart's first level. Agents outside all of them share one
  // card at the end, or they would take the best place on the screen.
  if (root.folders.length && root.agents.length >= LOOSE_MIN) {
    const loose = { ...make(LOOSE_ID, 'group', looseName), parent: ROOT_ID, depth: 1, agents: root.agents, totalAgents: root.agents.length }
    for (const agent of loose.agents) { agent.parent = LOOSE_ID; agent.depth = 2 }
    root.agents = []
    root.folders.push(loose)
    byId.set(LOOSE_ID, loose)
  }
  return { root, byId }
}

/** Ids from the root down to `id`, both included. */
export function chartPath(byId: Map<string, ChartNode>, id: string): string[] {
  const path: string[] = []
  for (let node = byId.get(id); node; node = node.parent ? byId.get(node.parent) : undefined) path.unshift(node.id)
  return path
}

type Block = { width: number; anchor: number; nodes: PlacedNode[]; links: ChartLink[] }

type Card = Omit<PlacedNode, 'x' | 'y'>

/** Agents of one folder, split into columns of cards. */
function stackColumns(node: ChartNode, full: boolean, spread: boolean): Card[][] {
  const card = (child: ChartNode) => ({ id: child.id, kind: 'agent' as const, node: child, ...CARD.agent })
  // Without folders the top card's agents are the chart's first level: spread them.
  if (spread) {
    const columns = Math.min(5, node.agents.length)
    const cards: Card[][] = Array.from({ length: columns }, () => [])
    node.agents.forEach((child, i) => cards[i % columns]!.push(card(child)))
    return cards
  }
  const folds = node.agents.length > STACK_PREVIEW + 1
  const shown = folds && !full ? node.agents.slice(0, STACK_PREVIEW) : node.agents
  const size = Math.max(STACK_COLUMN, Math.ceil(shown.length / 4))
  const cards: Card[][] = []
  for (let i = 0; i < shown.length; i += size) cards.push(shown.slice(i, i + size).map(card))
  if (folds) cards[cards.length - 1]!.push({ id: `more:${node.id}`, kind: 'more', node, hidden: node.agents.length - shown.length, ...CARD.more })
  return cards
}

/** Lays out everything beneath `root`: the organization, or a folder the reader stepped into. */
export function layoutAgentChart(root: ChartNode, open: Set<string>, full: Set<string> = new Set()): ChartLayout {
  function place(node: ChartNode, y: number): Block {
    const size = CARD[node.kind]
    const self: PlacedNode = { id: node.id, kind: node.kind, node, x: 0, y, ...size }
    if ((node !== root && !open.has(node.id)) || !(node.folders.length + node.agents.length)) {
      return { width: size.w, anchor: size.w / 2, nodes: [self], links: [] }
    }
    const link = (to: string, kind: ChartLink['kind'], lone = false): ChartLink => ({ id: `${node.id}>${to}`, from: node.id, to, kind, lone })
    const columns = node.agents.length ? stackColumns(node, full.has(node.id), node === root && !node.folders.length) : []

    // One stack and no subfolders: hang it straight off the folder's edge.
    if (!node.folders.length && columns.length === 1 && columns[0]!.length > 1) {
      const nodes = [self], links: ChartLink[] = []
      const x = LONE_PORT + TRUNK
      let cy = y + size.h + GAP.loneTop
      for (const card of columns[0]!) {
        nodes.push({ ...card, x, y: cy })
        links.push(link(card.id, 'hang', true))
        cy += card.h + GAP.stack
      }
      return { width: Math.max(size.w, x + CARD.agent.w), anchor: size.w / 2, nodes, links }
    }

    const top = y + size.h + GAP.level
    const nodes: PlacedNode[] = [], links: ChartLink[] = []
    const anchors: number[] = []
    let x = 0
    for (const column of columns) {
      const single = column.length === 1
      const inset = single ? 0 : TRUNK
      let cy = top
      for (const card of column) {
        nodes.push({ ...card, x: x + inset, y: cy })
        links.push(link(card.id, single ? 'drop' : 'hang'))
        cy += card.h + GAP.stack
      }
      anchors.push(x + (inset + CARD.agent.w + inset) / 2)
      x += inset + CARD.agent.w + GAP.sibling
    }
    for (const child of node.folders) {
      const block = place(child, top)
      for (const n of block.nodes) nodes.push({ ...n, x: n.x + x })
      links.push(link(child.id, 'drop'), ...block.links)
      anchors.push(x + block.anchor)
      x += block.width + GAP.sibling
    }
    let width = x - GAP.sibling
    // Center the parent over its first and last child, never outside its block.
    let anchor = (anchors[0]! + anchors[anchors.length - 1]!) / 2
    // Nearly over a middle child: line up with it, or the link gets a tiny kink.
    anchor = anchors.find(a => Math.abs(a - anchor) < 24) ?? anchor
    const overflow = Math.max(0, size.w / 2 - anchor)
    if (overflow) {
      for (const n of nodes) n.x += overflow
      anchor += overflow
      width += overflow
    }
    self.x = anchor - size.w / 2
    width = Math.max(width, self.x + size.w)
    return { width, anchor, nodes: [self, ...nodes], links }
  }
  const { anchor, nodes, links } = place(root, 0)
  for (const n of nodes) n.x -= anchor
  return { nodes, links }
}

/**
 * Which folders start open: breadth first, skipping any whose contents would
 * push the chart past `room`. A small workspace shows whole; a large one opens
 * on as much of its shape as stays readable.
 */
export function initialOpen(root: ChartNode, room: { w: number; h: number }): Set<string> {
  const open = new Set([root.id])
  const queue = root.folders.filter(node => node.kind === 'folder')
  // Past this many attempts the screen is long full.
  for (let tries = 0; queue.length && tries < 80; tries++) {
    const node = queue.shift()!
    if (!node.folders.length && !node.agents.length) continue
    open.add(node.id)
    const { nodes } = layoutAgentChart(root, open)
    const width = Math.max(...nodes.map(n => n.x + n.w)) - Math.min(...nodes.map(n => n.x))
    const height = Math.max(...nodes.map(n => n.y + n.h))
    if (width > room.w || height > room.h) open.delete(node.id)
    else queue.push(...node.folders)
  }
  return open
}

type Box = { x: number; y: number; w: number; h: number }

/**
 * Orthogonal link with rounded corners. Takes live boxes, so it can be redrawn
 * on every animation frame; corners shrink to nothing as the boxes converge.
 */
export function chartLinkPath(from: Box, to: Box, kind: ChartLink['kind'], lone: boolean, rtl = false): string {
  const dir = rtl ? -1 : 1
  const startY = from.y + from.h
  const n = (v: number) => Math.round(v * 100) / 100
  if (kind === 'hang') {
    const edge = rtl ? to.x + to.w : to.x
    const midY = to.y + to.h / 2
    const trunk = edge - dir * TRUNK
    if (lone) {
      const r = Math.max(0, Math.min(10, midY - startY, TRUNK))
      return `M${n(trunk)} ${n(startY)}V${n(midY - r)}Q${n(trunk)} ${n(midY)} ${n(trunk + dir * r)} ${n(midY)}H${n(edge)}`
    }
    const startX = from.x + from.w / 2
    const busY = startY + Math.max(0, Math.min(GAP.level / 2, (midY - startY) / 2))
    const side = Math.sign(trunk - startX) || 1
    const r1 = Math.max(0, Math.min(12, Math.abs(trunk - startX) / 2, busY - startY))
    const r2 = Math.max(0, Math.min(10, midY - busY - r1, TRUNK))
    return `M${n(startX)} ${n(startY)}V${n(busY - r1)}Q${n(startX)} ${n(busY)} ${n(startX + side * r1)} ${n(busY)}`
      + `H${n(trunk - side * r1)}Q${n(trunk)} ${n(busY)} ${n(trunk)} ${n(busY + r1)}`
      + `V${n(midY - r2)}Q${n(trunk)} ${n(midY)} ${n(trunk + dir * r2)} ${n(midY)}H${n(edge)}`
  }
  const startX = from.x + from.w / 2
  const endX = to.x + to.w / 2
  const busY = startY + (to.y - startY) / 2
  const side = Math.sign(endX - startX) || 1
  const r = Math.max(0, Math.min(12, Math.abs(endX - startX) / 2, Math.abs(busY - startY)))
  return `M${n(startX)} ${n(startY)}V${n(busY - r)}Q${n(startX)} ${n(busY)} ${n(startX + side * r)} ${n(busY)}`
    + `H${n(endX - side * r)}Q${n(endX)} ${n(busY)} ${n(endX)} ${n(busY + r)}V${n(to.y)}`
}

/** "4 agents · 2 folders": what sits beneath a node, at any depth. */
export function chartSummary(node: ChartNode, t: (key: string, params: any, count?: any) => string): string {
  const parts: string[] = []
  if (node.totalAgents) parts.push(t('agentChart.agents', { n: node.totalAgents }, node.totalAgents))
  if (node.totalFolders) parts.push(t('agentChart.folders', { n: node.totalFolders }, node.totalFolders))
  return parts.join(' · ') || t('agentChart.emptyFolder', {})
}
