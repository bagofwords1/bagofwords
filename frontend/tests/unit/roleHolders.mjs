import assert from 'node:assert/strict'

import { countRoleOnlyThroughGroup, resolveRoleHolders } from '../../composables/useRoleAssignments.ts'

const user = (id, name) => ({ id: `m-${id}`, user_id: id, user: { id, name, email: `${id}@example.com` } })
const members = [user('dana', 'Dana'), user('tom', 'Tom'), user('maya', 'Maya'), user('omar', 'Omar'), { id: 'inv', email: 'inv@example.com' }]
const finance = { id: 'fin', name: 'Finance', member_count: 3, member_user_ids: ['dana', 'tom', 'maya'] }
const ops = { id: 'ops', name: 'Operations', member_count: 3, member_user_ids: ['maya', 'omar'], member_membership_ids: ['inv'] }
const groups = [finance, ops]
const row = (role_id, principal_type, principal_id) => ({ id: `${role_id}-${principal_id}`, role_id, principal_type, principal_id })
const assignments = [
  row('analyst', 'group', 'fin'), row('analyst', 'group', 'ops'), row('analyst', 'user', 'dana'),
  row('auditor', 'user', 'omar'),
  // Left behind by a deleted group and a removed user.
  row('analyst', 'group', 'gone'), row('analyst', 'user', 'gone'),
]

const holders = resolveRoleHolders('analyst', assignments, groups, members)
assert.deepEqual(holders.groups.map(g => g.group.id), ['fin', 'ops'], 'deleted groups are left out')
assert.equal(holders.people.length, 5, 'each person once, removed users left out')
const person = key => holders.people.find(p => p.key === key)
assert.ok(person('user:dana').assignment, 'a direct assignment is kept beside the inherited one')
assert.deepEqual(person('user:dana').via.map(g => g.id), ['fin'])
assert.equal(person('user:tom').assignment, undefined, 'inherited only')
assert.deepEqual(person('user:maya').via.map(g => g.id), ['fin', 'ops'], 'every group is named')
assert.equal(person('membership:inv').pending, true, 'pending invites count')

// Dana holds it directly and Maya through Operations, so only Tom loses it.
assert.equal(countRoleOnlyThroughGroup('analyst', finance, assignments, groups), 1)
// Maya keeps it through Finance; Omar and the invite lose it.
assert.equal(countRoleOnlyThroughGroup('analyst', ops, assignments, groups), 2)

assert.deepEqual(resolveRoleHolders('unused', assignments, groups, members), { groups: [], people: [] })

console.log('roleHolders: ok')
