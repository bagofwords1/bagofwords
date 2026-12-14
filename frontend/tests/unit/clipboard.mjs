import assert from 'node:assert/strict'
import { test, beforeEach } from 'node:test'

import { copyText, tryCopyText } from '../../utils/clipboard.ts'

// Run: node --test tests/unit/clipboard.mjs
// Self-hosted installs served over plain http have no navigator.clipboard, so
// every copy button must fall back to the textarea + execCommand('copy') path.

let copied
let execResult
let appended

function fakeDocument() {
  const body = {
    appendChild(el) { appended.push(el); el.parentNode = body },
    removeChild(el) { appended = appended.filter((x) => x !== el) },
  }
  return {
    body,
    activeElement: null,
    createElement() {
      return {
        value: '', style: {},
        setAttribute() {}, focus() {}, select() {}, setSelectionRange() {},
      }
    },
    execCommand(cmd) {
      assert.equal(cmd, 'copy')
      if (execResult) copied = appended.at(-1).value
      return execResult
    },
  }
}

function setEnv({ secure, clipboard }) {
  globalThis.window = { isSecureContext: secure }
  Object.defineProperty(globalThis, 'navigator', { value: { clipboard }, configurable: true, writable: true })
  globalThis.document = fakeDocument()
}

beforeEach(() => { copied = undefined; execResult = true; appended = [] })

test('plain http (no navigator.clipboard) copies through the legacy path', async () => {
  setEnv({ secure: false, clipboard: undefined })
  await copyText('select 1')
  assert.equal(copied, 'select 1')
  assert.equal(appended.length, 0, 'the temporary textarea is removed')
})

test('a secure context uses the async clipboard API', async () => {
  let written
  setEnv({ secure: true, clipboard: { writeText: async (t) => { written = t } } })
  await copyText('https://bow/r/1')
  assert.equal(written, 'https://bow/r/1')
  assert.equal(copied, undefined, 'the legacy path is not used')
})

test('a denied clipboard API (iframe without clipboard-write) falls back', async () => {
  setEnv({ secure: true, clipboard: { writeText: async () => { throw new Error('NotAllowedError') } } })
  await copyText('prompt text')
  assert.equal(copied, 'prompt text')
})

test('when no path works, copyText rejects and tryCopyText returns false', async () => {
  execResult = false
  setEnv({ secure: false, clipboard: undefined })
  await assert.rejects(copyText('x'))
  assert.equal(await tryCopyText('x'), false)
  execResult = true
  assert.equal(await tryCopyText('x'), true)
})
