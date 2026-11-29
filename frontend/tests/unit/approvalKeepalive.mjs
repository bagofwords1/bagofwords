// A missed tool.confirmation must not leave "Waiting for your approval…"
// without buttons: the awaiting_approval keepalive rebuilds the card.
//   cd frontend && node tests/unit/approvalKeepalive.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';

const source = fs.readFileSync(new URL('../../utils/approvalKeepalive.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022}}).outputText;
const {applyApprovalKeepalive} = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'));

const conf = {confirmation_id: 'c1', tool_name: 'list_conversations', arguments: {limit: 50}, connection_name: 'Intercom'};
const keepalive = {stage: 'awaiting_approval', timing: false, remaining_seconds: 180, confirmation: conf};

// The bug: a placeholder execution built from the keepalive alone (the
// tool.confirmation event never reached this client).
const placeholder = {id: 'temp-1', tool_name: 'execute_mcp', status: 'running', progress_stage: 'awaiting_approval'};
assert.equal(applyApprovalKeepalive(placeholder, keepalive), true, 'missing card is attached');
assert.equal(placeholder.confirmation, conf);

// Already showing this card: nothing changes (no re-render churn).
assert.equal(applyApprovalKeepalive(placeholder, {...keepalive, confirmation: {...conf}}), false, 'same card kept');
assert.equal(placeholder.confirmation, conf);

// A newer ask on the same execution replaces the stale card.
const next = {...conf, confirmation_id: 'c2'};
assert.equal(applyApprovalKeepalive(placeholder, {...keepalive, confirmation: next}), true, 'newer ask replaces');
assert.equal(placeholder.confirmation.confirmation_id, 'c2');

// Not an approval keepalive, or an old server that sends no card: untouched.
const te = {id: 't', status: 'running'};
assert.equal(applyApprovalKeepalive(te, {stage: 'executing'}), false);
assert.equal(applyApprovalKeepalive(te, {stage: 'awaiting_approval', remaining_seconds: 10}), false);
assert.equal(applyApprovalKeepalive(null, keepalive), false);
assert.equal(te.confirmation, undefined);
console.log('PASS: awaiting_approval keepalive rebuilds a missed approval card');
