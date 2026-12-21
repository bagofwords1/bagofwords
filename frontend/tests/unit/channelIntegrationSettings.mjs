// composables/useChannelIntegrationSettings replaces code the Slack, Teams,
// Google Chat, WhatsApp and Email integration modals each carried: the two
// per-platform organization settings and the auto-link toggle. This pins what
// those copies did: which request each action sends, which toast follows, and
// that a failed toggle flips back.
import assert from 'node:assert/strict'
import { reactive, nextTick } from 'vue'

const calls = []
const toasts = []
let respond = () => ok({})
const ok = (data) => ({ status: { value: 'success' }, data: { value: data }, error: { value: null } })
const fail = (detail) => ({ status: { value: 'error' }, data: { value: null }, error: { value: { data: { detail } } } })

// The Nuxt auto-imports the composable relies on.
globalThis.useMyFetch = async (url, opts = {}) => { calls.push({ url, ...opts }); return respond(url, opts) }
globalThis.useToast = () => ({ add: (toast) => toasts.push(toast) })
globalThis.useI18n = () => ({ t: (key) => key })
globalThis.useFormatDate = () => ({ format: (value, opts) => `formatted:${value}:${Object.keys(opts).join(',')}` })

const { useChannelOrgSettings, useChannelAutoLink, useChannelDateFormat } =
  await import('../../composables/useChannelIntegrationSettings.ts')

const K = 'settings.integrations.channels.common'
const reset = () => { calls.length = 0; toasts.length = 0 }

// --- organization settings: the keys are per platform ------------------------
for (const platform of ['slack', 'teams', 'google_chat', 'whatsapp', 'email']) {
  reset()
  const s = useChannelOrgSettings(platform)
  assert.equal(s.announceNewReport.value, true, 'announce defaults to on')
  assert.equal(s.sessionMaxAgeHours.value, 120, 'session staleness defaults to 120 h')

  respond = () => ok({ config: { [`${platform}_announce_new_report`]: false, [`${platform}_session_max_age_hours`]: 48 } })
  await s.loadOrgSettings()
  assert.deepEqual(calls, [{ url: '/api/organization/settings' }], 'one GET loads both')
  assert.equal(s.announceNewReport.value, false)
  assert.equal(s.sessionMaxAgeHours.value, 48)

  reset(); respond = () => ok({})
  s.announceNewReport.value = true
  await s.saveAnnounceNewReport()
  assert.deepEqual(calls, [{ url: '/api/organization/settings', method: 'PUT',
    body: { config: { [`${platform}_announce_new_report`]: true } } }])
  assert.deepEqual(toasts, [{ title: `${K}.announceNewReportEnabled`, color: 'green' }])
  assert.equal(s.savingAnnounce.value, false)

  reset()
  s.sessionMaxAgeHours.value = 72
  await s.saveSessionMaxAge()
  assert.deepEqual(calls, [{ url: '/api/organization/settings', method: 'PUT',
    body: { config: { [`${platform}_session_max_age_hours`]: 72 } } }])
  assert.deepEqual(toasts, [{ title: `${K}.sessionStalenessSaved`, color: 'green' }])
}

// WhatsApp's own default; values the server does not hold leave the defaults.
{
  const s = useChannelOrgSettings('whatsapp', 24)
  assert.equal(s.sessionMaxAgeHours.value, 24)
  for (const config of [undefined, {}, { whatsapp_session_max_age_hours: 0, whatsapp_announce_new_report: 'yes' },
    { whatsapp_session_max_age_hours: '48' }, { teams_session_max_age_hours: 99 }]) {
    respond = () => ok({ config })
    await s.loadOrgSettings()
    assert.equal(s.sessionMaxAgeHours.value, 24, JSON.stringify(config))
    assert.equal(s.announceNewReport.value, true, JSON.stringify(config))
  }
  respond = () => fail('nope')
  await s.loadOrgSettings()
  assert.equal(s.sessionMaxAgeHours.value, 24, 'a failed load changes nothing')
}

// Turning the announcement off, and a failed save flipping the toggle back.
{
  const s = useChannelOrgSettings('slack')
  reset(); respond = () => ok({})
  s.announceNewReport.value = false
  await s.saveAnnounceNewReport()
  assert.deepEqual(toasts, [{ title: `${K}.announceNewReportDisabled`, color: 'green' }])

  reset(); respond = () => fail('Not allowed')
  await s.saveAnnounceNewReport()
  assert.equal(s.announceNewReport.value, true, 'the toggle flips back')
  assert.deepEqual(toasts, [{ title: `${K}.failedToUpdateSetting`, description: 'Not allowed', color: 'red' }])

  reset(); respond = () => ({ status: { value: 'error' }, data: { value: null }, error: { value: { message: 'Network down' } } })
  await s.saveSessionMaxAge()
  assert.deepEqual(toasts, [{ title: `${K}.failedToUpdateSetting`, description: 'Network down', color: 'red' }])
  assert.equal(s.savingSessionMaxAge.value, false)
}

// Session staleness: whole hours from 1 to 720, or nothing is sent.
{
  const s = useChannelOrgSettings('teams')
  for (const bad of [0, -1, 721, 1.5, NaN, '24', null]) {
    reset()
    s.sessionMaxAgeHours.value = bad
    await s.saveSessionMaxAge()
    assert.deepEqual(calls, [], `${bad} sends nothing`)
    assert.deepEqual(toasts, [{ title: `${K}.sessionStalenessInvalid`, color: 'amber' }])
  }
  for (const good of [1, 720]) {
    reset(); respond = () => ok({})
    s.sessionMaxAgeHours.value = good
    await s.saveSessionMaxAge()
    assert.equal(calls.length, 1, `${good} is sent`)
  }
}

// --- auto-link by email --------------------------------------------------------
{
  let updated = 0
  // New connection: on, and nothing to save to yet.
  const fresh = useChannelAutoLink({}, () => updated++)
  assert.equal(fresh.autoLinkByEmail.value, true)
  reset()
  await fresh.saveAutoLinkByEmail()
  assert.deepEqual(calls, [], 'no integration id, no request')

  // Existing connection: follows the stored value, also when it changes later.
  const props = reactive({ integrationData: { id: 'int-1', platform_config: { auto_link_by_email: false, team_id: 'T1' } } })
  const a = useChannelAutoLink(props, () => updated++)
  assert.equal(a.autoLinkByEmail.value, false)
  props.integrationData = { id: 'int-1', platform_config: { auto_link_by_email: true, team_id: 'T1' } }
  await nextTick()
  assert.equal(a.autoLinkByEmail.value, true)

  // Saving sends the whole platform_config with the one flag changed.
  reset(); respond = () => ok({})
  a.autoLinkByEmail.value = false
  await a.saveAutoLinkByEmail()
  assert.deepEqual(calls, [{ url: '/api/settings/integrations/int-1', method: 'PUT',
    body: { platform_config: { auto_link_by_email: false, team_id: 'T1' } } }])
  assert.deepEqual(toasts, [{ title: `${K}.autoLinkDisabled`, color: 'green' }])
  assert.equal(updated, 1, 'the parent is told')

  reset(); respond = () => ok({})
  a.autoLinkByEmail.value = true
  await a.saveAutoLinkByEmail()
  assert.deepEqual(toasts, [{ title: `${K}.autoLinkEnabled`, color: 'green' }])
  assert.equal(updated, 2)

  reset(); respond = () => fail('Forbidden')
  a.autoLinkByEmail.value = false
  await a.saveAutoLinkByEmail()
  assert.equal(a.autoLinkByEmail.value, true, 'the toggle flips back')
  assert.deepEqual(toasts, [{ title: `${K}.failedToUpdateSetting`, description: 'Forbidden', color: 'red' }])
  assert.equal(updated, 2, 'the parent is not told about a failed save')
  assert.equal(a.savingAutoLink.value, false)
}

// --- dates ---------------------------------------------------------------------
{
  const formatDate = useChannelDateFormat()
  assert.equal(formatDate(undefined), `${K}.na`)
  assert.equal(formatDate(''), `${K}.na`)
  assert.equal(formatDate('2026-12-21T10:00:00Z'), 'formatted:2026-12-21T10:00:00Z:year,month,day,hour,minute')
}

console.log('useChannelIntegrationSettings: org settings, auto-link and dates match the replaced copies')
