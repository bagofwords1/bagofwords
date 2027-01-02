// Run: node --experimental-strip-types --test tests/unit/connectionError.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readableConnectionError } from '../../utils/connectionError.ts'

test('a plain message is shown as it is, with nothing to expand', () => {
  assert.deepEqual(readableConnectionError('Connection refused'), { summary: 'Connection refused', details: '' })
  assert.deepEqual(readableConnectionError(''), { summary: '', details: '' })
})

test('an identity provider body is reduced to its sentence, and kept whole as details', () => {
  const raw = 'Authentication failed: Failed to authenticate with Azure AD: HTTP 401 {"error":"invalid_client","error_description":"AADSTS7000215: Invalid client secret provided. Ensure the secret being sent in the request is the client secret value. Trace ID: 8310 Correlation ID: 2019 Timestamp: 2027-01-01 23:11:50Z","error_codes":[7000215]}'
  const { summary, details } = readableConnectionError(raw)
  assert.equal(summary, 'Authentication failed: Failed to authenticate with Azure AD: HTTP 401. Invalid client secret provided. Ensure the secret being sent in the request is the client secret value.')
  assert.equal(details, raw)
})

test('other API shapes are read too; braces that are not JSON are left alone', () => {
  assert.equal(readableConnectionError('HTTP 403 {"error":{"code":"Forbidden","message":"No access to workspace"}}').summary, 'HTTP 403. No access to workspace')
  assert.deepEqual(readableConnectionError('Bad template {name} in URL'), { summary: 'Bad template {name} in URL', details: '' })
  assert.deepEqual(readableConnectionError('HTTP 500 {"status":500}'), { summary: 'HTTP 500 {"status":500}', details: '' })
})
