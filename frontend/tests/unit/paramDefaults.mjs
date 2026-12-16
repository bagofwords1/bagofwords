import assert from 'node:assert/strict'

import { buildRunParams, isDefaultValue, normalizeParamValue } from '../../composables/useParamDefaults.ts'

// A Run sends only values that differ from the defaults; all defaults is a
// plain Run that may refresh the shared result. "Differs" has to mean what it
// means to the server (query_params._coerce_scalar), or a filter is dropped or
// a default run turns personal.
const spec = (type, def, extra = {}) => ({ name: 'p', type, default: def, source: 'input', ...extra })
const same = (s, raw) => isDefaultValue(s, normalizeParamValue(s, raw))

// string / id: verbatim - the server keeps whitespace
for (const type of ['string', 'id']) {
  assert.equal(same(spec(type, 'ACME'), 'ACME'), true, `${type}: the default itself`)
  assert.equal(same(spec(type, 'ACME'), ' ACME '), false, `${type}: spaces are a different value`)
  assert.equal(same(spec(type, 'ACME'), 'acme'), false, `${type}: case is a different value`)
}

// number: numerically, whatever the text says
for (const [def, typed, expected] of [[1, '1.0', true], [1, ' 1 ', true], [2021, '2021', true], [2021, '2022', false], [0, '0', true], [1, 'x', false]]) {
  assert.equal(same(spec('number', def), typed), expected, `number ${def} vs "${typed}"`)
}

// date: surrounding spaces are stripped by the server
assert.equal(same(spec('date', '2026-01-01'), ' 2026-01-01 '), true)
assert.equal(same(spec('date', '2026-01-01'), '2026-01-02'), false)

// empty text input = use the default, whatever the default is
for (const s of [spec('string', 'USA'), spec('number', 5), spec('string', null)]) {
  assert.equal(same(s, ''), true, 'empty text is the default')
  assert.equal(same(s, undefined), true, 'untouched is the default')
}

// explicit "All" (a select's null option)
assert.equal(same(spec('string', 'USA'), null), false, 'All over a non-null default is a value')
assert.equal(same(spec('string', null), null), true, 'All when All is the default')
// input_identity_default: the server never uses spec.default - nothing given
// resolves to the runner's identity, so any typed value is a filter
const idDefault = spec('string', 'EMEA', { source: 'input_identity_default' })
assert.equal(same(idDefault, null), true, 'null falls back to the identity binding server-side')
assert.equal(same(idDefault, ''), true, 'empty input: the identity binding')
assert.equal(same(idDefault, 'EMEA'), false, 'typing the declared default is still a filter')
assert.equal(same(idDefault, 'APAC'), false)
assert.deepEqual(buildRunParams([{ ...idDefault, name: 'region' }], { region: 'EMEA' }), { region: 'EMEA' })
assert.deepEqual(buildRunParams([{ ...idDefault, name: 'region' }], {}), {}, 'untouched: a plain Run')

// list: comma text vs array default
assert.equal(same(spec('list', ['a', 'b']), 'a, b'), true)
assert.equal(same(spec('list', ['a', 'b']), 'a'), false)

// the body that is actually sent
const specs = [spec('string', 'USA', { name: 'country' }), spec('number', 2021, { name: 'year' }), spec('string', null, { name: 'city' })]
assert.deepEqual(buildRunParams(specs, { country: 'USA', year: '2021', city: '' }), {}, 'all defaults -> plain Run')
assert.deepEqual(buildRunParams(specs, { country: ' USA', year: '2021.0', city: null }), { country: ' USA' })
assert.deepEqual(buildRunParams(specs, { country: null, year: 2021 }), { country: null }, 'explicit All is sent as null')
assert.deepEqual(buildRunParams(specs, { country: 'Canada', year: '2020', city: 'Paris' }), { country: 'Canada', year: '2020', city: 'Paris' })

console.log('PASS: run params - defaults, typed equality, explicit All')
