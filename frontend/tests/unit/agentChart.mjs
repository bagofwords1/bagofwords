import assert from 'node:assert/strict'
import { test } from 'node:test'

import { ROOT_ID, agentKey, buildAgentChart, chartLinkPath, chartPath, folderKey, initialOpen, layoutAgentChart } from '../../utils/agentChart.ts'

// Run: node --test tests/unit/agentChart.mjs
// The org chart on /agents/chart: folders and agents in, placed cards out.

const folder = (id, parent_id = null) => ({ id, name: id, parent_id })
const agent = (id, folder_id = null) => ({ id, name: id, folder_id })
const many = (n, folder_id) => Array.from({ length: n }, (_, i) => agent(`${folder_id}-${i}`, folder_id))
const everything = byId => new Set([...byId.keys()])

function assertNoOverlap(nodes) {
  nodes.forEach((a, i) => nodes.slice(i + 1).forEach(b => {
    const apart = a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y
    assert.ok(apart, `${a.id} overlaps ${b.id}`)
  }))
}

test('nests folders and counts everything beneath them', () => {
  const { root, byId } = buildAgentChart([folder('a'), folder('b', 'a')], [agent('x', 'b'), agent('y')], 'Org')
  assert.equal(root.totalAgents, 2)
  assert.equal(root.totalFolders, 2)
  assert.equal(byId.get(folderKey('a')).totalAgents, 1)
  assert.deepEqual(chartPath(byId, agentKey('x')), [ROOT_ID, folderKey('a'), folderKey('b'), agentKey('x')])
})

test('items in a folder the caller cannot see surface at the root', () => {
  const { root } = buildAgentChart([folder('b', 'hidden')], [agent('x', 'hidden')], 'Org')
  assert.equal(root.folders.length, 1)
  assert.equal(root.agents.length, 1)
})

test('cards never overlap, in deep, wide and unbalanced trees', () => {
  const folders = [folder('a'), folder('b'), folder('c', 'a'), folder('d', 'c'), folder('e', 'c'), folder('f', 'b'), folder('empty', 'b')]
  const agents = [...many(1, 'a'), ...many(3, 'c'), ...many(40, 'd'), ...many(1, 'e'), ...many(9, 'f'), agent('loose')]
  const { root, byId } = buildAgentChart(folders, agents, 'Org')
  assertNoOverlap(layoutAgentChart(root, everything(byId)).nodes)
  const full = layoutAgentChart(root, everything(byId), everything(byId))
  assertNoOverlap(full.nodes)
  assert.equal(full.nodes.filter(n => n.kind === 'agent').length, agents.length)
})

test('every card but the root has exactly one link', () => {
  const { root, byId } = buildAgentChart([folder('a'), folder('b', 'a')], [...many(12, 'b'), agent('x')], 'Org')
  const { nodes, links } = layoutAgentChart(root, everything(byId))
  assert.deepEqual(links.map(l => l.to).sort(), nodes.slice(1).map(n => n.id).sort())
})

test('a closed folder hides its contents; a long one folds the rest', () => {
  const { root } = buildAgentChart([folder('a')], many(10, 'a'), 'Org')
  assert.equal(layoutAgentChart(root, new Set([ROOT_ID])).nodes.length, 2)
  const open = new Set([ROOT_ID, folderKey('a')])
  assert.equal(layoutAgentChart(root, open).nodes.find(n => n.kind === 'more').hidden, 4)
})

test('a folder can be the top of the chart, open or not', () => {
  const { byId } = buildAgentChart([folder('a'), folder('b', 'a'), folder('c')], [...many(3, 'b'), agent('x', 'a'), agent('y', 'c')], 'Org')
  const { nodes } = layoutAgentChart(byId.get(folderKey('a')), new Set())
  assert.deepEqual(nodes.map(n => n.id).sort(), [agentKey('x'), folderKey('a'), folderKey('b')])
  const flat = layoutAgentChart(byId.get(folderKey('b')), new Set()).nodes
  assert.equal(new Set(flat.slice(1).map(n => n.y)).size, 1, 'its agents spread out when there is nothing else')
})

test('the opening view stays inside the room it is given', () => {
  const folders = Array.from({ length: 5 }, (_, i) => [folder(`t${i}`), folder(`t${i}x`, `t${i}`), folder(`t${i}y`, `t${i}`)]).flat()
  const { root } = buildAgentChart(folders, folders.flatMap(f => many(2, f.id)), 'Org')
  const { nodes } = layoutAgentChart(root, initialOpen(root, { w: 1800, h: 1100 }))
  assert.ok(Math.max(...nodes.map(n => n.x + n.w)) - Math.min(...nodes.map(n => n.x)) <= 1800)
  assert.ok(nodes.length > 6)
})

test('links stay valid paths while cards sit on top of each other', () => {
  const box = { x: 0, y: 0, w: 200, h: 60 }
  for (const kind of ['drop', 'hang']) for (const lone of [true, false]) assert.doesNotMatch(chartLinkPath(box, box, kind, lone), /NaN|Infinity|undefined/)
})
