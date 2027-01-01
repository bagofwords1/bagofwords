import assert from 'node:assert/strict'

import {
  agentsInSelection, buildAgentFolderOptions, coveringFolders, selectedInsideFolders, shortenFolderPath,
} from '../../composables/useAgentFolderOptions.ts'

// Run: node frontend/tests/unit/agentFolderScope.mjs

const tree = [
  { id: 'fin', name: 'Finance', parent_id: null },
  { id: 'emea', name: 'EMEA', parent_id: 'fin' },
  { id: 'de', name: 'Germany', parent_id: 'emea' },
  { id: 'ber', name: 'Berlin', parent_id: 'de' },
  { id: 'mkt', name: 'Marketing', parent_id: null },
]
const all = buildAgentFolderOptions(tree, () => true)
const covers = (ids, folders = all) => Object.fromEntries(coveringFolders(ids, folders))

// A selected folder covers its whole branch, however deep, and nothing else.
assert.deepEqual(covers(['fin']), { fin: 'fin', emea: 'fin', de: 'fin', ber: 'fin' })
assert.deepEqual(covers([]), {})
// The nearest selected folder is the one named.
assert.deepEqual(covers(['fin', 'de']), { fin: 'fin', emea: 'fin', de: 'de', ber: 'de' })

// A folder the user can't query ends the branch: what is under it must not be
// shown as covered (or absorbed), because the run wouldn't include it.
{
  const partial = buildAgentFolderOptions(tree, (f) => f.id !== 'emea')
  assert.deepEqual(covers(['fin'], partial), { fin: 'fin' })
  const agents = [{ id: 'a', folder_id: 'ber' }, { id: 'b', folder_id: 'fin' }, { id: 'c' }]
  assert.deepEqual(agentsInSelection(agents, [], ['fin'], partial).map((a) => a.id), ['b'])
  assert.deepEqual(agentsInSelection(agents, ['c'], ['fin'], all).map((a) => a.id), ['a', 'b', 'c'])
  assert.deepEqual(agentsInSelection(agents, [], [], all).length, 3, 'no selection is every agent')
}

// Counts reach every ancestor; a folder doesn't count itself.
assert.deepEqual(
  selectedInsideFolders([{ folder_id: 'ber' }, { folder_id: null }, { folder_id: 'gone' }], ['de'], all),
  { ber: 1, de: 1, emea: 2, fin: 2 },
)

// Shortening keeps the closest folder.
assert.equal(shortenFolderPath('Finance / EMEA / Germany / Berlin'), 'Finance / … / Berlin')
assert.equal(shortenFolderPath('Finance / EMEA / Germany'), 'Finance / EMEA / Germany')
assert.equal(shortenFolderPath(''), '')

console.log('agentFolderScope: ok')
