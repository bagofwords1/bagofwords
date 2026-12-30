// Real Chromium: thumbs up / down under an answer of an app's chat
// (artifact-globals.js: ChatMessages, ChatMessage, useConversation().feedback).
//
// The contract:
//   - a stored answer that has ended carries the two thumbs; a question, a
//     running answer and a ChatMessage given no onFeedback carry none;
//   - a vote shows at once and is sent as bow.conversations.feedback
//     ({op: 'feedback', id, messageId, direction, message}); pressing the
//     chosen thumb again takes it back (direction 0);
//   - a thumbs down is sent at once, then asks what went wrong; the note is
//     optional and is sent as a second vote carrying it;
//   - a failed vote puts the last saved one back and sets chat.error;
//   - a history page read before the vote landed does not undo it;
//   - showFeedback={false} hides the thumbs.
//
//   cd frontend && PW_CHROMIUM_PATH=/path/to/chrome node tests/unit/artifactChatFeedback.mjs
import assert from 'node:assert/strict';
import {start, run, sendStarted, finish, pageOf, a, u, CONV} from './support/chatHarness.mjs';

const app = (props = '{}') => `<script>
(function () {
  var h = React.createElement;
  window.__hookType = typeof window.useConversation; window.__msgsVersion = 0;
  function App() {
    var chat = useConversation({conversationId: 'c1'});
    window.__chat = chat;
    return h('div', {style: {height: '700px', display: 'flex', flexDirection: 'column'}},
      h(ChatMessages, Object.assign({chat: chat}, ${props})));
  }
  ReactDOM.createRoot(document.getElementById('root')).render(h(App));
})();
</script>`;

const HISTORY = pageOf([
  u('q1', 'Which genres sell best?'),
  a('a1', 'Rock leads.', {feedback: null}),
  u('q2', 'And last month?'),
  a('a2', 'Latin led.', {feedback: {direction: -1, message: 'Wrong month'}}),
]);
const AUTO = {get: CONV, list: {items: [CONV], next_before: null}, messages: HISTORY};

const box = (s, id) => s.frame.locator(`[data-message-id="${id}"] [data-testid="bow-chat-feedback"]`);
const up = (s, id) => box(s, id).locator('[data-testid="bow-chat-feedback-up"]');
const down = (s, id) => box(s, id).locator('[data-testid="bow-chat-feedback-down"]');
const form = (s, id) => box(s, id).locator('[data-testid="bow-chat-feedback-form"]');
const input = (s, id) => box(s, id).locator('[data-testid="bow-chat-feedback-input"]');
async function shows(s, id, direction, what) {
  const deadline = Date.now() + 8000;
  for (;;) {
    const seen = await box(s, id).getAttribute('data-direction');
    if (seen === String(direction)) break;
    if (Date.now() > deadline) throw new Error((what || 'vote') + ': expected ' + direction + ', saw ' + seen);
    await new Promise((r) => setTimeout(r, 15));
  }
  assert.equal(await up(s, id).getAttribute('aria-pressed'), String(direction === 1));
  assert.equal(await down(s, id).getAttribute('aria-pressed'), String(direction === -1));
}
// The note's question is shown (1) or not (0): waits for the render.
async function asks(s, id, n, what) {
  const deadline = Date.now() + 8000;
  while ((await form(s, id).count()) !== n) {
    if (Date.now() > deadline) throw new Error((what || 'the question') + ': expected ' + n + ', saw ' + (await form(s, id).count()));
    await new Promise((r) => setTimeout(r, 15));
  }
}
const opened = async (env, extra = {}) => {
  const s = await start(env, {code: app(extra.props), auto: {...AUTO, ...(extra.auto || {})}});
  await s.until((c) => c.messages.length === 4, 'the history');
  return s;
};
const saved = (messageId, feedback) => ({id: messageId, feedback});
// As sent over the port: keys left undefined are not part of the request.
const args = (request) => JSON.parse(JSON.stringify(request.args));

await run('artifactChatFeedback', [{name: 'ended answers carry the thumbs, with the vote history holds', fn: async (env) => {
  const s = await opened(env);
  assert.equal(await s.frame.locator('[data-testid="bow-chat-feedback"]').count(), 2, 'answers only, not questions');
  await shows(s, 'a1', 0);
  await shows(s, 'a2', -1);
  // A stored note does not open the question again.
  await asks(s, 'a2', 0);
  assert.equal(await up(s, 'a1').getAttribute('aria-label'), 'Good answer');
  assert.equal(await down(s, 'a1').getAttribute('aria-label'), 'Bad answer');
  assert.ok((await s.chat()).keys.includes('feedback'), 'the hook exposes feedback');
  assert.deepEqual((await s.chat()).messages.map((m) => m.feedback),
    [null, null, null, {direction: -1, message: 'Wrong month'}]);
  await s.done();
}}, {name: 'a thumbs up shows at once, is sent, and is taken back by pressing it again', fn: async (env) => {
  const s = await opened(env, {auto: {feedback: 'hold'}});
  await up(s, 'a1').click();
  await shows(s, 'a1', 1, 'before the server answered');
  const sent = await s.take('feedback');
  assert.deepEqual(args(sent), {op: 'feedback', id: 'c1', messageId: 'a1', direction: 1});
  await asks(s, 'a1', 0, 'a thumbs up asks nothing');
  await s.reply(sent.id, saved('a1', {direction: 1, message: null}));
  await shows(s, 'a1', 1);
  await up(s, 'a1').click();
  await shows(s, 'a1', 0, 'taken back');
  const back = await s.take('feedback');
  assert.deepEqual(args(back), {op: 'feedback', id: 'c1', messageId: 'a1', direction: 0});
  await s.reply(back.id, null);
  await shows(s, 'a1', 0);
  // The other answer's vote never moved.
  await shows(s, 'a2', -1);
  await s.done();
}}, {name: 'a thumbs down is sent at once, then the optional note as a second vote', fn: async (env) => {
  const s = await opened(env, {auto: {feedback: 'hold'}});
  await down(s, 'a1').click();
  await shows(s, 'a1', -1);
  const first = await s.take('feedback');
  assert.deepEqual(args(first), {op: 'feedback', id: 'c1', messageId: 'a1', direction: -1});
  await s.reply(first.id, saved('a1', {direction: -1, message: null}));
  await asks(s, 'a1', 1, 'it asks what went wrong');
  assert.equal(await input(s, 'a1').getAttribute('placeholder'), 'What went wrong? (optional)');
  assert.equal(await input(s, 'a1').evaluate((el) => el === document.activeElement), true, 'the note has the focus');
  await input(s, 'a1').fill('  The currency is wrong  ');
  await box(s, 'a1').locator('[data-testid="bow-chat-feedback-send"]').click();
  const second = await s.take('feedback');
  assert.deepEqual(args(second), {op: 'feedback', id: 'c1', messageId: 'a1', direction: -1, message: 'The currency is wrong'});
  await s.reply(second.id, saved('a1', {direction: -1, message: 'The currency is wrong'}));
  await asks(s, 'a1', 0, 'sent: the question closes');
  await shows(s, 'a1', -1);
  await s.until((c) => c.messages[1].feedback && c.messages[1].feedback.message === 'The currency is wrong', 'the saved note');
  await s.done();
}}, {name: 'the note is optional: Cancel, Escape and an empty note send nothing more', fn: async (env) => {
  const s = await opened(env, {auto: {feedback: saved('a1', {direction: -1, message: null})}});
  for (const [how, close] of Object.entries({
    cancel: () => box(s, 'a1').locator('[data-testid="bow-chat-feedback-cancel"]').click(),
    escape: () => input(s, 'a1').press('Escape'),
    'empty send': () => box(s, 'a1').locator('[data-testid="bow-chat-feedback-send"]').click(),
    'blank enter': async () => { await input(s, 'a1').fill('   '); await input(s, 'a1').press('Enter'); },
  })) {
    await down(s, 'a1').click();
    await shows(s, 'a1', -1);
    await asks(s, 'a1', 1);
    await close();
    await asks(s, 'a1', 0, how + ' closes the question');
    await shows(s, 'a1', -1, 'the vote stays');
    // Back to no vote for the next way of closing.
    await down(s, 'a1').click();
    await shows(s, 'a1', 0);
  }
  // The thumb shows before its request is sent: wait for the last one, or it
  // is missing here and lands in the next scenario's log.
  const votes = async () => (await s.log()).filter((e) => e.op === 'feedback').map((e) => [e.args.direction, e.args.message]);
  for (const deadline = Date.now() + 8000; (await votes()).length < 8 && Date.now() < deadline;) await new Promise((r) => setTimeout(r, 15));
  const sent = await votes();
  assert.deepEqual(sent, [[-1, undefined], [0, undefined], [-1, undefined], [0, undefined], [-1, undefined], [0, undefined], [-1, undefined], [0, undefined]]);
  await s.done();
}}, {name: 'Enter sends the note, Shift+Enter adds a line', fn: async (env) => {
  const s = await opened(env, {auto: {feedback: 'hold'}});
  await down(s, 'a1').click();
  await s.take('feedback');
  await input(s, 'a1').pressSequentially('one');
  await input(s, 'a1').press('Shift+Enter');
  await input(s, 'a1').pressSequentially('two');
  await asks(s, 'a1', 1);
  await input(s, 'a1').press('Enter');
  const sent = await s.take('feedback');
  assert.equal(sent.args.message, 'one\ntwo');
  await s.done();
}}, {name: 'changing the vote replaces it; the later vote decides what shows', fn: async (env) => {
  const s = await opened(env, {auto: {feedback: 'hold'}});
  await down(s, 'a2').click();  // was -1: taken back
  await shows(s, 'a2', 0);
  const back = await s.take('feedback');
  await up(s, 'a2').click();
  await shows(s, 'a2', 1);
  const upVote = await s.take('feedback');
  assert.deepEqual([back.args.direction, upVote.args.direction], [0, 1]);
  // The earlier answer arrives last: it does not win.
  await s.reply(upVote.id, saved('a2', {direction: 1, message: null}));
  await s.reply(back.id, null);
  await shows(s, 'a2', 1);
  await s.done();
}}, {name: 'a failed vote puts the saved one back and says so', fn: async (env) => {
  const s = await opened(env, {auto: {feedback: 'hold'}});
  await up(s, 'a2').click();
  await shows(s, 'a2', 1);
  const sent = await s.take('feedback');
  await s.fail(sent.id, {code: 'UNAVAILABLE', message: 'Could not save your feedback'});
  await shows(s, 'a2', -1, 'back to the saved vote');
  const c = await s.until((c) => c.error, 'the error');
  assert.deepEqual(c.error, {code: 'UNAVAILABLE', message: 'Could not save your feedback'});
  assert.equal(c.messages[3].feedback.message, 'Wrong month', 'the saved note is back too');
  assert.match(await s.frame.locator('[data-testid="bow-chat-error"]').innerText(), /Could not save your feedback/);
}}, {name: 'a history page read before the vote landed does not undo it', fn: async (env) => {
  // The history is answered by hand, so the later read can be held.
  const s = await start(env, {code: app(), auto: {...AUTO, feedback: saved('a1', {direction: 1, message: null}), messages: 'hold'}, waitLoad: false});
  const first = await s.take('messages');
  await s.reply(first.id, HISTORY);
  await s.until((c) => c.messages.length === 4, 'the history');
  await up(s, 'a1').click();
  await shows(s, 'a1', 1);
  await s.take('feedback');
  await s.call('reload');
  const read = await s.take('messages');
  await s.reply(read.id, HISTORY);  // read before the vote landed: no vote on a1
  await new Promise((r) => setTimeout(r, 150));
  await shows(s, 'a1', 1);
  await shows(s, 'a2', -1);
  await s.done();
}}, {name: 'a running answer has no thumbs until it is stored', fn: async (env) => {
  const s = await start(env, {code: app().replace("{conversationId: 'c1'}", ''), auto: {feedback: 'hold'}});
  const req = await sendStarted(s, 'Which genres sell best?', 'm1');
  await s.event(req.id, {type: 'text', block: 'b1', text: 'Rock leads.'});
  await s.until((c) => c.messages.length === 2 && c.messages[1].text === 'Rock leads.', 'the streamed answer');
  assert.equal(await s.frame.locator('[data-testid="bow-chat-feedback"]').count(), 0);
  // The hook refuses a vote on it too.
  await s.call('feedback', 'm1', 1);
  await new Promise((r) => setTimeout(r, 100));
  assert.equal(await s.count('feedback'), 0);
  await finish(s, req, pageOf([u('p-m1', 'Which genres sell best?'), a('m1', 'Rock leads.', {feedback: null})]));
  await shows(s, 'm1', 0);
  await up(s, 'm1').click();
  assert.deepEqual(args(await s.take('feedback')), {op: 'feedback', id: 'c1', messageId: 'm1', direction: 1});
  await s.done();
}}, {name: 'showFeedback={false} hides the thumbs; labels are the app\'s', fn: async (env) => {
  const hidden = await opened(env, {props: '{showFeedback: false}'});
  assert.equal(await hidden.frame.locator('[data-testid="bow-chat-feedback"]').count(), 0);
  await hidden.done();
  const s = await opened(env, {props: "{labels: {goodAnswer: 'Bonne réponse', badAnswer: 'Mauvaise réponse', feedbackPrompt: 'Que s\\'est-il passé ?', feedbackSend: 'Envoyer', cancel: 'Annuler'}}",
    auto: {feedback: saved('a1', {direction: -1, message: null})}});
  assert.equal(await up(s, 'a1').getAttribute('aria-label'), 'Bonne réponse');
  await down(s, 'a1').click();
  assert.equal(await input(s, 'a1').getAttribute('placeholder'), "Que s'est-il passé ?");
  assert.equal(await box(s, 'a1').locator('[data-testid="bow-chat-feedback-send"]').innerText(), 'Envoyer');
  assert.equal(await box(s, 'a1').locator('[data-testid="bow-chat-feedback-cancel"]').innerText(), 'Annuler');
  await s.done();
}}, {name: 'a ChatMessage given no onFeedback draws no thumbs', fn: async (env) => {
  // The harness's default app renders each message through ChatMessage alone.
  const s = await start(env, {opts: {conversationId: 'c1'}, auto: AUTO});
  await s.until((c) => c.messages.length === 4, 'the history');
  assert.equal(await s.frame.locator('[data-testid="bow-chat-feedback"]').count(), 0);
  await s.done();
}}]);
