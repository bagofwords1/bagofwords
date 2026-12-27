// Real Chromium: what an app's chat shows while a tool waits for the viewer's
// approval (artifact-globals.js).
//
// The question itself, with Allow / Deny, is drawn by the page that hosts the
// app (ArtifactApprovalPrompt; its broker is covered in embedSession.mjs). The
// app is code its viewer did not write, so here the contract is what it must
// NOT be able to do:
//   - the SDK and the hook expose nothing that answers an approval, and the
//     chat never sends such a request;
//   - ChatMessages only says that the running answer waits, from the stream's
//     `approval` events (pending, then closed) or from history;
//   - the app does not decide whether approvals are asked for (the page does).
//
//   cd frontend && PW_CHROMIUM_PATH=/path/to/chrome node tests/unit/artifactChatApprovals.mjs
import assert from 'node:assert/strict';
import {start, run, sendStarted, finish, pageOf, a, u} from './support/chatHarness.mjs';

const POLICY = {available: true, agents_mode: 'auto', agents: [], model: null, approvals: true};
const LIST_APP = `<script>
(function () {
  var h = React.createElement;
  window.__hookType = typeof window.useConversation; window.__msgsVersion = 0;
  function App() {
    var chat = useConversation();
    window.__chat = chat;
    return h('div', {style: {height: '700px', display: 'flex', flexDirection: 'column'}}, h(ChatMessages, {chat: chat}));
  }
  ReactDOM.createRoot(document.getElementById('root')).render(h(App));
})();
</script>`;

const ask = (id, extra = {}) => ({type: 'approval', status: 'pending', id, tool: 't1', name: 'post_message',
  title: 'Post message · Team chat', summary: 'Post to ops', details: '{\n  "channel": "ops"\n}', effect: 'external', ...extra});
const notes = (s) => s.frame.locator('[data-testid="bow-chat-approval"]');
const waitNotes = async (s, n) => {
  const deadline = Date.now() + 8000;
  while ((await notes(s).count()) !== n) {
    if (Date.now() > deadline) throw new Error('expected ' + n + ' waiting note(s), saw ' + (await notes(s).count()));
    await new Promise((r) => setTimeout(r, 15));
  }
};
const noAnswerSent = async (s) => {
  const ops = (await s.log()).map((e) => e.op);
  assert.ok(!ops.some((op) => /approv/i.test(String(op))), 'the app sent no approval request: ' + ops.join(','));
};

await run('artifactChatApprovals', [{name: 'the app has nothing that answers an approval', fn: async (env) => {
  const s = await start(env, {code: LIST_APP, auto: {policy: POLICY}});
  const surface = await s.dom(() => ({
    sdk: Object.keys(window.bow.conversations).filter((k) => /approv/i.test(k)),
    hook: Object.keys(window.__chat).filter((k) => /approv/i.test(k)),
  }));
  assert.deepEqual(surface, {sdk: [], hook: []});
  // Whatever an app passes, it is the page that decides to ask for approvals.
  const req = await sendStarted(s, 'Tell the team', 'answer');
  assert.ok(!('approvals' in req.args), 'the app does not say whether approvals are asked for');
  await s.event(req.id, ask('ap1'));
  await waitNotes(s, 1);
  // The note is not a control: nothing in it can be pressed to decide.
  assert.equal(await notes(s).locator('button, [role="button"], a, input').count(), 0);
  await notes(s).first().click();
  await noAnswerSent(s);
  await s.event(req.id, {type: 'completed', status: 'error'});
  await waitNotes(s, 0);
}}, {name: 'a running answer says it waits, until the tool moves on', fn: async (env) => {
  const s = await start(env, {code: LIST_APP, auto: {policy: POLICY}});
  const req = await sendStarted(s, 'Tell the team', 'answer');
  await s.events(req.id, [{type: 'tool', id: 't1', name: 'execute_mcp', title: 'Post message', status: 'in_progress'}, ask('ap1'), ask('ap1')]);
  await waitNotes(s, 1);
  assert.match(await notes(s).first().innerText(), /Waiting for your approval: Post message · Team chat/);
  // The call's arguments are for the page's prompt, not repeated by the app.
  assert.doesNotMatch(await notes(s).first().innerText(), /channel/);
  await s.event(req.id, {type: 'approval', id: 'ap1', status: 'closed'});
  await waitNotes(s, 0);
  await finish(s, req, pageOf([u('q', 'Tell the team'), a('answer', 'Posted.')]));
  await waitNotes(s, 0);
  await noAnswerSent(s);
  await s.done();
}}, {name: 'history shows the note on a running answer only', fn: async (env) => {
  const s = await start(env, {code: LIST_APP, auto: {policy: POLICY}});
  await s.call('select', 'c9');
  const read = await s.take('messages');
  const pending = {id: 'ap7', tool: 't1', name: 'post_message', title: 'Post message · Team chat', summary: null, details: null, effect: null};
  await s.reply(read.id, pageOf([u('q0', 'Earlier'), a('m0', 'Done.', {approvals: [{id: 'old', title: 'Old call'}]}),
    u('q', 'Tell the team'), a('m1', '', {status: 'in_progress', approvals: [pending]})]));
  await waitNotes(s, 1);
  assert.equal(await notes(s).first().getAttribute('data-approval-id'), 'ap7');
  await noAnswerSent(s);
}}]);
