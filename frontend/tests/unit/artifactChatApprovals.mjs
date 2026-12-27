// Real Chromium: tool approvals in an app's chat (artifact-globals.js).
//
// A connector tool that asks before it runs reaches the app as an `approval`
// event. The contract:
//   - a message is sent with approvals on only when the chat draws them (a
//     mounted ChatMessages, or useConversation({approvals:true})) AND the
//     policy says this viewer's session may answer them;
//   - ChatMessages shows a pending approval as a card on the running answer;
//     Allow / Deny answers it once through bow.conversations.approve and the
//     card leaves; a `closed` event removes it without a click;
//   - a refused answer keeps the card and shows as chat.error;
//   - a running answer read back from history shows what it still waits on.
//
//   cd frontend && PW_CHROMIUM_PATH=/path/to/chrome node tests/unit/artifactChatApprovals.mjs
import assert from 'node:assert/strict';
import {start, run, sendStarted, finish, pageOf, a, u} from './support/chatHarness.mjs';

const POLICY = {available: true, agents_mode: 'auto', agents: [], model: null, approvals: true};
const LIST_APP = (opts) => `<script>
(function () {
  var h = React.createElement;
  window.__hookType = typeof window.useConversation; window.__msgsVersion = 0;
  function App() {
    var chat = useConversation(${JSON.stringify(opts === undefined ? null : opts)});
    window.__chat = chat;
    return h('div', {style: {height: '700px', display: 'flex', flexDirection: 'column'}}, h(ChatMessages, {chat: chat}));
  }
  ReactDOM.createRoot(document.getElementById('root')).render(h(App));
})();
</script>`;

const ask = (id, extra = {}) => ({type: 'approval', status: 'pending', id, tool: 't1', name: 'post_message',
  title: 'Post message · Team chat', summary: 'Post to ops', details: '{\n  "channel": "ops"\n}', effect: 'external', ...extra});
const cards = (s) => s.frame.locator('[data-testid="bow-chat-approval"]');
const waitCards = async (s, n) => {
  const deadline = Date.now() + 8000;
  while ((await cards(s).count()) !== n) {
    if (Date.now() > deadline) throw new Error('expected ' + n + ' approval card(s), saw ' + (await cards(s).count()));
    await new Promise((r) => setTimeout(r, 15));
  }
};

await run('artifactChatApprovals', [{name: 'a pending approval is a card, answered once by Allow, or removed when the tool moves on', fn: async (env) => {
  const s = await start(env, {code: LIST_APP(), auto: {policy: POLICY}});
  const req = await sendStarted(s, 'Tell the team', 'answer');
  assert.equal(req.args.approvals, true, 'a chat that draws approvals asks for them');
  await s.events(req.id, [{type: 'tool', id: 't1', name: 'execute_mcp', title: 'Post message', status: 'in_progress'}, ask('ap1')]);
  await waitCards(s, 1);
  const card = cards(s).first();
  assert.equal((await card.locator('[data-testid="bow-chat-approval-title"]').innerText()).trim(), 'Post message · Team chat');
  assert.match(await card.innerText(), /Post to ops/);
  assert.match(await card.locator('pre').textContent(), /"channel": "ops"/);
  // The same pending event again (a repeat) is still one card.
  await s.event(req.id, ask('ap1'));
  await card.locator('[data-testid="bow-chat-approval-allow"]').click();
  const answer = await s.take('approve');
  assert.deepEqual(answer.args, {op: 'approve', id: 'c1', approvalId: 'ap1', approved: true});
  assert.equal(await cards(s).count(), 1, 'the card stays until the answer is in');
  await s.reply(answer.id, {id: 'ap1', approved: true});
  await waitCards(s, 0);
  assert.equal(await s.count('approve'), 1, 'one click, one answer');

  // A second request the tool gives up on: closed without a click.
  await s.event(req.id, ask('ap2'));
  await waitCards(s, 1);
  await s.event(req.id, {type: 'approval', id: 'ap2', status: 'closed'});
  await waitCards(s, 0);
  await finish(s, req, pageOf([u('q', 'Tell the team'), a('answer', 'Posted.')]));
  await waitCards(s, 0);
  await s.done();
}}, {name: 'Deny answers false, and a refused answer keeps the card and shows the error', fn: async (env) => {
  const s = await start(env, {code: LIST_APP(), auto: {policy: POLICY}});
  const req = await sendStarted(s, 'Tell the team', 'answer');
  await s.event(req.id, ask('ap1'));
  await waitCards(s, 1);
  await cards(s).locator('[data-testid="bow-chat-approval-deny"]').click();
  const answer = await s.take('approve');
  assert.equal(answer.args.approved, false);
  await s.fail(answer.id, {code: 'conversation.unavailable', message: 'Approvals are not enabled for this application'});
  const c = await s.until((c) => c.error, 'the refusal shown');
  assert.equal(c.error.code, 'conversation.unavailable');
  assert.equal(await cards(s).count(), 1);
  assert.equal(c.messages.at(-1).approvals.length, 1);
  // An answer that ends takes its requests with it.
  await s.event(req.id, {type: 'completed', status: 'error'});
  await waitCards(s, 0);
}}, {name: 'approvals are asked for only where the chat draws them and the session may answer', fn: async (env) => {
  const sent = async (options) => {
    const s = await start(env, options);
    return (await sendStarted(s, 'hello', 'answer')).args.approvals;
  };
  assert.equal(await sent({code: LIST_APP(), auto: {policy: {...POLICY, approvals: false}}}), false, 'the session may not answer');
  assert.equal(await sent({code: LIST_APP(), auto: {policy: {available: true, agents: []}}}), false, 'an older host says nothing');
  assert.equal(await sent({auto: {policy: POLICY}}), false, 'a custom list that never opted in');
  assert.equal(await sent({opts: {approvals: true}, auto: {policy: POLICY}}), true, 'a custom list that opted in');
}}, {name: 'a running answer read from history shows what it waits on, and can be answered', fn: async (env) => {
  const s = await start(env, {code: LIST_APP(), auto: {policy: POLICY}});
  await s.call('select', 'c9');
  const read = await s.take('messages');
  const pending = {id: 'ap7', tool: 't1', name: 'post_message', title: 'Post message · Team chat', summary: null, details: null, effect: null};
  await s.reply(read.id, pageOf([u('q', 'Tell the team'), a('m1', '', {status: 'in_progress', approvals: [pending]}),
    // A finished answer never asks, whatever it carries.
  ]));
  await waitCards(s, 1);
  await cards(s).locator('[data-testid="bow-chat-approval-allow"]').click();
  const answer = await s.take('approve');
  assert.deepEqual(answer.args, {op: 'approve', id: 'c9', approvalId: 'ap7', approved: true});
  await s.reply(answer.id, {id: 'ap7', approved: true});
  await waitCards(s, 0);
}}, {name: 'a finished answer shows no approval, whatever it carries', fn: async (env) => {
  const s = await start(env, {code: LIST_APP(), auto: {policy: POLICY}});
  await s.call('select', 'c9');
  const read = await s.take('messages');
  await s.reply(read.id, pageOf([u('q', 'Tell the team'), a('m1', 'Done.', {approvals: [{id: 'ap7', title: 'Post message'}]})]));
  await s.until((c) => !c.loading && c.messages.length === 2, 'history loaded');
  assert.equal(await cards(s).count(), 0);
  await s.done();
}}]);
