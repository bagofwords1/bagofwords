const fs = require('fs')
const path = require('path')
const { chromium } = require('playwright')
// BOW_LOOP_DIR: a working dir holding seed.json (from tools/agent/seed_org.py: admin + one member, with tokens)
const S = process.env.BOW_LOOP_DIR || process.cwd()
const seed = JSON.parse(fs.readFileSync(path.join(S, 'seed.json'), 'utf8'))
const ORG = seed.organization.id
const API = 'http://localhost:8000/api'
const tokens = { admin: seed.admin.token, member: seed.members[0].token }

async function api(who, method, url, body) {
  const r = await fetch(API + url, {
    method,
    headers: { Authorization: `Bearer ${tokens[who]}`, 'X-Organization-Id': ORG, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await r.text()
  let json; try { json = JSON.parse(text) } catch { json = text }
  return { status: r.status, json }
}

async function page(who, shots, { locale } = {}) {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 2 })
  await ctx.addCookies([{ name: 'auth.token', value: tokens[who], domain: 'localhost', path: '/' }])
  if (locale) await ctx.addInitScript((l) => localStorage.setItem('bow.locale', l), locale)
  const p = await ctx.newPage()
  fs.mkdirSync(shots, { recursive: true })
  const log = fs.createWriteStream(path.join(shots, `${who}-api.jsonl`), { flags: 'a' })
  p.on('response', (res) => { if (res.url().includes('/api/')) log.write(JSON.stringify({ m: res.request().method(), u: res.url().replace(/^https?:\/\/[^/]+/, ''), s: res.status() }) + '\n') })
  p.on('pageerror', (e) => log.write(JSON.stringify({ pageerror: String(e) }) + '\n'))
  const shot = async (name) => p.screenshot({ path: path.join(shots, name + '.png') })
  return { browser, p, shot }
}
module.exports = { api, page, ORG, S }
