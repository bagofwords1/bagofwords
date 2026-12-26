import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

// Run: node tests/unit/traceQueryEditMode.mjs
// A result card in the run trace offers one of two things. A viewer who can
// read the run's report gets Edit: the query itself, run only (no Save, for
// anyone). Anyone else (an agent manager seeing someone else's run: the query
// routes 404 there) gets "Edit a copy": the code as a new saved query of their
// own, in the agent panel's "New query" form. Until the trace knows which, the
// card offers neither.

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')
const trace = read('../../components/console/TraceModal.vue')
const card = read('../../components/tools/ToolWidgetPreview.vue')
const form = read('../../components/entity/EntityEditModal.vue')

// The trace picks the mode from the viewer's access, and none while unknown.
const provided = trace.match(/provide\(QUERY_EDIT_MODE,\s*computed\(\(\)\s*=>\s*([^\n]+)\)\)/)
assert.ok(provided, 'the trace provides the edit mode')
assert.match(provided[1], /!conversation\.value\s*\?\s*'none'/, 'no button before the conversation loads')
assert.match(provided[1], /viewer_can_read_queries\s*\?\s*'edit'\s*:\s*'copy'/, 'readers edit, everyone else copies')

// Edit in the trace never saves.
const editor = trace.match(/<QueryCodeEditorModal[\s\S]*?\/>/)
assert.ok(editor, 'the trace mounts the query editor')
assert.match(editor[0], /:preview-only="true"/, 'the trace editor is run only for everyone')

// The copy opens the create form, prefilled, behind run_custom_code.
const copy = trace.match(/<EntityEditModal[\s\S]*?\/>/)
assert.ok(copy, 'the trace mounts the new-query form')
assert.match(copy[0], /v-if="canRunCustomCode"/, 'the form is gated on run_custom_code')
assert.match(copy[0], /:entity-id="null"/, 'the copy is a new query, never the original')
for (const prop of ['initial-code', 'initial-title', 'ds-ids'])
  assert.match(copy[0], new RegExp(`:${prop}=`), `the form gets ${prop}`)

// The click goes where the mode says.
const open = trace.match(/function openQueryEditor\([\s\S]*?\n\}/)
assert.ok(open, 'the trace handles editQuery')
assert.match(open[0], /if \(!conversation\.value\) return/, 'a click before the conversation loads does nothing')
assert.match(open[0], /viewer_can_read_queries\)\s*\{[\s\S]*showQueryEditor\.value = true[\s\S]*return[\s\S]*showNewQuery\.value = true/,
  'readers get the editor, everyone else the form')

// The card: hidden on 'none', relabelled on 'copy', and it hands over the agents.
assert.match(card, /editHidden = computed\(\(\) => queryEditModeRef\?\.value === 'none'\)/)
const buttons = card.match(/v-if="queryId && canRunCustomCode[^"]*"/g) || []
assert.equal(buttons.length, 2, 'both Edit buttons')
for (const b of buttons) assert.match(b, /!editHidden/, 'each Edit button hides on none')
assert.match(card, /editAsCopy \? t\('tools\.widgetPreview\.openAsNewQuery'\)/, 'copy mode says so')
assert.match(card, /dataSourceIds:\s*\(\(props\.toolExecution as any\)\?\.data_sources/, 'the click carries the run\'s agents')

// The form uses the prefill instead of the template.
assert.match(form, /props\.dsIds\?\.length \? \[\.\.\.props\.dsIds\]/, 'the agents come from the trace')
assert.match(form, /if \(props\.initialCode\) \{ code\.value = props\.initialCode; return \}/, 'the code comes from the trace')

console.log('traceQueryEditMode: ok')
