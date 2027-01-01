import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createSessionGuard } from '../../utils/sessionGuard.ts'

// Run: node --test tests/unit/sessionGuard.mjs
// The session guard leaves for sign-in when the session is really over, and
// stays out of the way of every other refused request.

const MINE = 'Bearer mine'
const refused = { status: 401, authorization: MINE, organizationId: 'org-1' }
const removed = { ...refused, status: 403, detail: 'User is not a member of this organization' }

function setup(overrides = {}) {
  const calls = []
  const onRefused = createSessionGuard({
    currentAuthorization: () => MINE,
    cookieAuthorization: () => MINE,
    isProtectedPage: () => true,
    checkSession: async () => { calls.push('check'); return { status: 401 } },
    goToSignIn: () => calls.push('sign-in'),
    goHome: () => calls.push('home'),
    reload: () => calls.push('reload'),
    leaveMs: 5,
    ...overrides,
  })
  return { calls, onRefused }
}
const answers = (calls, session) => async () => { calls.push('check'); return session }

test('several requests refused together make one check and one trip to sign-in', async () => {
  const { calls, onRefused } = setup()
  await Promise.all([1, 2, 3, 4].map(() => onRefused(refused)))
  assert.deepEqual(calls, ['check', 'sign-in'])
})

test('a refusal that is not about the session stays on the page', async () => {
  for (const status of [200, 500]) {
    const { calls, onRefused } = setup({ checkSession: async () => ({ status }) })
    await onRefused(refused)
    assert.deepEqual(calls, [], `session check answered ${status}`)
  }
  const { calls, onRefused } = setup({ checkSession: async () => { throw new Error('offline') } })
  await onRefused(refused)
  assert.deepEqual(calls, [])
})

test('other credentials, a signed-out tab, public pages and other statuses are never checked', async () => {
  const cases = [
    [{}, { ...refused, authorization: 'Bearer embed' }],
    [{}, { ...refused, authorization: '' }],
    [{ currentAuthorization: () => null }, refused],
    [{ isProtectedPage: () => false }, refused],
    [{}, { ...refused, status: 404 }],
    [{}, { ...removed, detail: 'Permission denied' }],
  ]
  for (const [deps, request] of cases) {
    const { calls, onRefused } = setup(deps)
    await onRefused(request)
    assert.deepEqual(calls, [])
  }
})

test('a refused session check needs no second one', async () => {
  const { calls, onRefused } = setup()
  await onRefused({ ...refused, isSessionCheck: true })
  assert.deepEqual(calls, ['sign-in'])
})

test('a session another tab replaced is loaded instead of signed out', async () => {
  const { calls, onRefused } = setup({ cookieAuthorization: () => 'Bearer other' })
  await onRefused(refused)
  assert.deepEqual(calls, ['check', 'reload'])
})

test('losing one of several organizations goes home; still belonging to it does not', async () => {
  const lost = setup()
  const stays = setup()
  const a = setup({ checkSession: answers(lost.calls, { status: 200, organizationIds: ['org-2'] }), goHome: () => lost.calls.push('home') })
  const b = setup({ checkSession: answers(stays.calls, { status: 200, organizationIds: ['org-1'] }) })
  await a.onRefused(removed)
  await b.onRefused(removed)
  assert.deepEqual(lost.calls, ['check', 'home'])
  assert.deepEqual([stays.calls, b.calls], [['check'], []])
})
