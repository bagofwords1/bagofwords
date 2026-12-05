import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'

import { folderActions, moveTargets, pathLabel, sharesPayload } from '../../utils/dashboardFolders.ts'
import {
  DEFAULT_STATE,
  isBrowsing,
  isNormalQuery,
  parseListQuery,
  switchTab,
  toApiParams,
  toFacetParams,
  toRouteQuery,
  accessLabel,
  emptyDescriptionKey,
} from '../../utils/dashboardList.ts'

// Dashboard folders (dashfold01): what the page shows and sends. The rules
// themselves are the server's (tests/e2e/dashboards/test_dashboard_folders.py).

const NOW = new Date('2026-12-03T10:00:00Z')
const F1 = '0b6a1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a51'
const F2 = '1c7b2f3e-4d5e-4f60-9b0c-1d2e3f4a5b62'
const params = (state) => toApiParams(state, NOW, { view: 'grid' })

test('a folder menu offers only what the server says the reader may do', () => {
  assert.deepEqual(folderActions(['view']), ['open', 'openPage'])
  assert.deepEqual(folderActions(['view', 'add', 'create_folder']), ['open', 'openPage'])
  assert.deepEqual(
    folderActions(['view', 'add', 'create_folder', 'rename', 'share', 'move', 'delete', 'limit_access', 'transfer']),
    ['open', 'openPage', 'rename', 'share', 'move', 'delete'],
  )
  assert.deepEqual(folderActions(undefined), ['open', 'openPage'])
})

test('the move picker never offers where it is, itself, or anything below itself', () => {
  const tree = [
    { id: 'a', name: 'Finance', path: [], depth: 1 },
    { id: 'b', name: 'Q4', path: [{ id: 'a', name: 'Finance' }], depth: 2 },
    { id: 'c', name: 'Board', path: [{ id: 'a', name: 'Finance' }, { id: 'b', name: 'Q4' }], depth: 3 },
    { id: 'd', name: 'Sales', path: [], depth: 1 },
  ]
  const ids = (xs) => xs.map(x => x.id)
  assert.deepEqual(ids(moveTargets(tree, { kind: 'dashboard', id: 'x', currentFolderId: 'b' })), ['a', 'c', 'd'])
  assert.deepEqual(ids(moveTargets(tree, { kind: 'folder', id: 'b', currentFolderId: 'a' })), ['d'])
  assert.deepEqual(ids(moveTargets(tree, { kind: 'folder', id: 'a', currentFolderId: null })), ['d'])
  // Searching matches a folder by its own name or any folder above it.
  assert.deepEqual(ids(moveTargets(tree, { kind: 'dashboard', id: 'x', currentFolderId: null }, 'fin')), ['a', 'b', 'c'])
  assert.deepEqual(ids(moveTargets(tree, { kind: 'dashboard', id: 'x', currentFolderId: null }, 'BOARD')), ['c'])
  assert.equal(pathLabel(tree[2]), 'Finance › Q4')
  assert.equal(pathLabel(tree[0]), '')
})

test('the share payload holds each person or group once, never the owner, only known roles', () => {
  const rows = [
    { type: 'user', id: 'u1', role: 'view' },
    { type: 'user', id: 'u1', role: 'edit' },
    { type: 'group', id: 'u1', role: 'manage' },
    { type: 'user', id: 'owner', role: 'manage' },
    { type: 'user', id: 'u2', role: 'owner' },
  ]
  assert.deepEqual(sharesPayload(rows, 'owner'), [
    { user_id: 'u1', role: 'view' },
    { group_id: 'u1', role: 'manage' },
  ])
})

test('the folder lives in the URL, and only a real id', () => {
  const state = parseListQuery({ folder: F1.toUpperCase() })
  assert.equal(state.folder, F1)
  assert.deepEqual(toRouteQuery(state), { folder: F1 })
  assert.equal(parseListQuery({ folder: 'root' }).folder, '')
  assert.equal(parseListQuery({ folder: '../x' }).folder, '')
  assert.equal(isNormalQuery({ folder: F1 }), true)
  assert.equal(isNormalQuery({ folder: 'nope' }), false)
  assert.equal(DEFAULT_STATE.folder, '')
})

test('browsing sends the place; searching or filtering looks everywhere', () => {
  assert.equal(params({ ...DEFAULT_STATE }).folder, 'root')
  assert.equal(params({ ...DEFAULT_STATE, folder: F1 }).folder, F1)
  assert.equal(params({ ...DEFAULT_STATE, folder: F1, type: 'doc' }).folder, F1) // the type narrows the place
  for (const change of [{ q: 'sales' }, { starred: true }, { status: 'draft' }, { agents: [F2] }, { edited: '7' }]) {
    const state = { ...DEFAULT_STATE, folder: F1, ...change }
    assert.equal(isBrowsing(state), false, JSON.stringify(change))
    assert.equal('folder' in params(state), false, JSON.stringify(change))
  }
  const sharedChip = { ...DEFAULT_STATE, tab: 'shared', access: 'folder' }
  assert.equal(isBrowsing(sharedChip), false)
  assert.equal(params(sharedChip).access, 'folder')
  // The counts are the tab's, wherever the reader is.
  assert.equal('folder' in toFacetParams({ ...DEFAULT_STATE, folder: F1 }, NOW, {}), false)
})

test('switching tabs leaves the folder; an empty folder says so', () => {
  assert.equal(switchTab({ ...DEFAULT_STATE, folder: F1 }, 'shared').folder, '')
  assert.equal(emptyDescriptionKey({ ...DEFAULT_STATE, folder: F1 }), 'dashboardFolders.emptyFolder')
  assert.equal(emptyDescriptionKey({ ...DEFAULT_STATE, folder: F1, q: 'x' }), 'dashboards.emptyFiltered')
  assert.equal(emptyDescriptionKey({ ...DEFAULT_STATE }), 'dashboards.emptyMy')
})

test('a card reached through a folder names the folder', () => {
  const card = { id: 'x', mode: 'page', published: true, role: 'view', access: { reasons: ['folder'], primary: 'folder', via_name: 'Finance' } }
  assert.deepEqual(accessLabel(card), { key: 'dashboards.reason.folder', params: { name: 'Finance' }, icon: 'i-heroicons-folder-open' })
  assert.equal(accessLabel({ ...card, access: { reasons: ['folder'], primary: 'folder', via_name: null } }).key, 'dashboards.reason.folderAny')
})

test('every locale has the folder strings, with the same keys as English', () => {
  const flatten = (o, p = '') => Object.entries(o).flatMap(([k, v]) =>
    v && typeof v === 'object' ? flatten(v, `${p}${k}.`) : [`${p}${k}`])
  const load = (l) => JSON.parse(readFileSync(new URL(`../../../locales/${l}.json`, import.meta.url), 'utf8'))
  const en = load('en')
  const want = flatten(en.dashboardFolders).sort()
  const errs = Object.keys(en.errors).filter(k => k.startsWith('dashboard_folder.')).sort()
  assert.ok(errs.length >= 10)
  for (const l of ['en', 'es', 'he', 'fr', 'sv', 'ar', 'ru', 'de', 'pt', 'it']) {
    const cat = load(l)
    assert.deepEqual(flatten(cat.dashboardFolders).sort(), want, l)
    for (const k of errs) assert.ok(cat.errors[k], `${l} errors.${k}`)
    for (const k of ['folder', 'project']) assert.ok(cat.dashboards.access[k], `${l} access.${k}`)
    for (const k of ['folder_shared', 'folder_access_request']) assert.ok(cat.notifications.content[k]?.title, `${l} ${k}`)
  }
})
