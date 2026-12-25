// Settings → Models and onboarding render one provider form
// (utils/llmProviderForm.ts). These are its rules: what each provider needs
// before it can be tested, and what is sent.
//
// Run: cd frontend && node tests/unit/llmProviderForm.mjs
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'

// utils/ modules import their siblings without an extension (Vite resolves
// them); resolve those to the .ts file here.
registerHooks({
  resolve(specifier, context, next) {
    try { return next(specifier, context) } catch (err) {
      if (specifier.startsWith('.')) return next(`${specifier}.ts`, context)
      throw err
    }
  },
})

const form = await import('../../utils/llmProviderForm.ts')

const missing = (type, credentials, saved = false) => form.missingFields(type, credentials, saved)

// Bedrock takes an API key everywhere it can be set up; onboarding had no way to.
assert.deepEqual(missing('bedrock', { region: 'us-east-1', auth_mode: 'iam' }), [])
assert.deepEqual(missing('bedrock', { region: 'us-east-1', auth_mode: 'api_key' }), ['api_key'])
assert.deepEqual(missing('bedrock', { region: 'us-east-1', auth_mode: 'access_keys', aws_access_key_id: 'A' }), ['aws_secret_access_key'])
assert.deepEqual(missing('bedrock', { auth_mode: 'iam' }), ['region'])

assert.deepEqual(missing('azure', { endpoint_url: 'https://x' }), ['api_key'])
assert.deepEqual(missing('azure', { endpoint_url: 'https://x', auth_mode: 'entra_default' }), [])
assert.deepEqual(missing('azure', { endpoint_url: 'https://x', auth_mode: 'entra_client_secret', tenant_id: 't', client_id: 'c' }), ['client_secret'])
assert.deepEqual(missing('vertex', { project_id: 'p' }), [])
assert.deepEqual(missing('vertex', { auth_mode: 'service_account', service_account_json: '{}' }), [], 'the key names its project')
assert.deepEqual(missing('custom', { base_url: 'http://localhost:11434/v1' }), [], 'a local server may need no key')
assert.deepEqual(missing('openai', { api_key: '  ' }), ['api_key'])

// A blank secret on a saved provider keeps the stored one; a blank setting does not.
assert.deepEqual(missing('openai', { api_key: null }, true), [])
assert.deepEqual(missing('custom', { base_url: '' }, true), ['base_url'])

const row = (over) => ({
  key: 'k', model_id: 'm', name: '', draft: false, is_custom: false, is_preset: true, is_enabled: true,
  kind: 'chat', image: false, decisionFormat: 'systemone', supports_vision: false, supports_vision_override: null,
  context_window_tokens: null, context_window_tokens_override: null, ...over,
})
const draft = over => row({ draft: true, is_custom: true, is_preset: false, ...over })

{
  const [chat, decision, preset] = form.sentModels([
    draft({ model_id: ' my-chat ', context_window_tokens: 32000, supports_vision: true }),
    draft({ model_id: 'my-router', name: 'Router', kind: 'decision', decisionFormat: 'openai' }),
    row({ model_id: 'known', name: 'Known', context_window_tokens: 200000 }),
    draft({ model_id: '' }),
    draft({ model_id: 'unticked', is_enabled: false }),
  ])
  assert.deepEqual([chat.model_id, chat.name, chat.model_kind], ['my-chat', 'my-chat', 'chat'])
  assert.deepEqual([chat.context_window_tokens_override, chat.supports_vision_override], [32000, true])
  assert.deepEqual([decision.name, decision.model_kind, decision.config], ['Router', 'decision', { decision_format: 'openai' }])
  assert.equal(chat.config, undefined)
  assert.ok(!('model_kind' in preset) && !('context_window_tokens' in preset), 'the catalog speaks for its own models')
}
assert.equal(form.sentModels([draft({ model_id: '' }), draft({ model_id: 'x', is_enabled: false })]).length, 0)

// A saved model is always sent, off or not. A test also says what it is and how it is asked.
{
  const saved = row({ id: '1', is_enabled: false, kind: 'decision', config: { decision_format: 'openai' } })
  const [toSave] = form.sentModels([saved])
  assert.equal(toSave.is_enabled, false)
  assert.ok(!('model_kind' in toSave) && !('config' in toSave))
  const [toTest] = form.sentModels([saved], 'test')
  assert.deepEqual([toTest.model_kind, toTest.config], ['decision', { decision_format: 'openai' }])
}

// What the chosen sign-in hides is not sent with it.
{
  const role = { region: 'r', role_arn: 'arn:x', external_id: 'e', role_session_name: 's' }
  assert.equal(form.sentCredentials('bedrock', { ...role, auth_mode: 'iam' }, [], []).external_id, 'e')
  const key = form.sentCredentials('bedrock', { ...role, auth_mode: 'api_key' }, [], [])
  assert.deepEqual([key.role_arn, key.external_id, key.role_session_name], ['', '', ''])
}

// Header rows survive the round trip to a saved provider and back.
{
  const headers = [{ key: 'X-Team', value: 'data' }, { key: '', value: 'dropped' }]
  const forwards = [
    { header: 'X-User', kind: 'user.email', extra: '' },
    { header: 'X-Dept', kind: 'membership.attr', extra: 'department' },
    { header: 'X-Fixed', kind: 'static', extra: 'a:b' },
    { header: 'X-Bad', kind: 'membership.attr', extra: ' ' },
  ]
  const sent = form.sentCredentials('openai', { api_key: 'k' }, headers, forwards)
  assert.deepEqual(sent.headers, { 'X-Team': 'data' })
  assert.deepEqual(form.savedHeaderRows(sent), { headers: headers.slice(0, 1), forwards: forwards.slice(0, 3) })
}

// Editing shows the saved settings and never a secret.
{
  const bedrock = form.savedCredentials('bedrock', { region: 'eu-west-1', auth_mode: 'api_key' })
  assert.deepEqual([bedrock.region, bedrock.auth_mode, bedrock.api_key], ['eu-west-1', 'api_key', null])
  assert.equal(form.savedCredentials('custom', { base_url: 'http://x', verify_ssl: false }).verify_ssl, false)
  assert.equal(form.savedCredentials('custom', { base_url: 'http://x' }).verify_ssl, true)
}

assert.deepEqual(form.duplicateModelIds([row({ model_id: 'a' }), draft({ model_id: ' a' }), draft({ model_id: '' }), draft({ model_id: '' })]), ['a'])
assert.equal(form.freeProviderName('OpenAI', ['openai', 'OpenAI 2']), 'OpenAI 3')
assert.equal(form.hasModelsToSave('custom', [row({ is_enabled: false })], ['x']), false)
assert.equal(form.hasModelsToSave('litellm', [], ['x']), true)


// Onboarding needs a model that can hold a conversation.
assert.equal(form.hasChatModel('custom', [draft({ kind: 'decision' }), row({ image: true })], []), false)
assert.equal(form.hasChatModel('custom', [draft({ kind: 'decision' }), draft({ model_id: 'c' })], []), true)

console.log('llmProviderForm: ok')
