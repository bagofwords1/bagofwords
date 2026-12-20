# Feedback Loop — "make the browser tool more customizable: user agent, stealth"

A browser connection could say only *where* the agent may browse (URL patterns,
downloads). It could not say *how the browser presents itself*, so every site saw
a default headless Chromium: a `HeadlessChrome` user agent and
`navigator.webdriver = true`. Sites that refuse automated browsers refused the
agent, and an internal site had nothing to recognise it by.

This loop validates the change: identity (user agent, locale, time zone, window
size) and an opt-in stealth mode on the **connection**, a per-call `viewport` on
`browser_navigate`, and a working `query` on `browser_extract`.

## Root cause (validated)

- `BrowserConfig` had two fields, `url_patterns` and `allow_downloads`
  (`backend/app/schemas/data_sources/configs.py`).
- `BrowserSessionManager.open` created the context with a viewport, the downloads
  flag and the service-worker mode only — no user agent, locale or time zone
  (`backend/app/ai/tools/implementations/_browser_common.py`).
- `browser_connection_for` returned the **first** browser connection among a
  report's data sources, and a scope kept one session regardless of connection. With
  two browser connections attached, the second one's allowlist was never used: its
  URLs were answered "outside this browser connection's allowed URLs". Per-connection
  identity is meaningless until that is fixed, so it is fixed here.
- `browser_navigate.viewport` was applied only to artifact previews; the URL path
  ignored it.
- `browser_extract.query` did nothing; its own description said so.
- Connection configs are not validated against their schema on save. For a browser
  that matters: an unknown time zone makes every session of the connection fail to
  open. `browser` is now in `_validate_connection_config`
  (`backend/app/services/connection_service.py`).

Found by the loop, not known beforehand: `playwright-stealth` parses a Chrome
version out of the user agent it is given and crashed the launch
(`AttributeError: 'NoneType' object has no attribute 'groups'`) for stealth plus a
custom user agent such as `AcmePortalClient/3`. The user agent is now left to the
browser context and the library never sees the admin's string
(`test_stealth_keeps_an_explicit_user_agent`).

## Loop A — deterministic (no LLM, no network)

A local page records the request headers it receives and reports what page script
can read; the real session manager opens it once per identity.

```bash
cd backend
uv sync --frozen --extra dev
export PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers     # cloud sandboxes
uv run python ../tools/agent/browser_identity_probe.py
```

The first case is the unchanged default, which is also what every connection got
before the change:

```
=== default (nothing configured) === ok
  "webdriver": true,
  "userAgent": "Mozilla/5.0 (X11; Linux x86_64) ... HeadlessChrome/158.0.0.0 Safari/537.36",
```

With the change (exit code 0; full output in
`media/pr/browser-connection-identity/probe.txt`):

```
=== default (nothing configured) === ok
=== configured identity === ok          # UA, de-DE, Europe/Berlin, 1440x800 all observed by the site
=== stealth === ok                      # webdriver false, no "Headless" in UA / sec-ch-ua / brands, plugins > 0
=== stealth + locale/time zone === ok   # Accept-Language "fr-FR,fr;q=0.9" == navigator.languages
=== per-call viewport over the connection's === ok   # 390x844 wins over 1440x800
```

The same checks are regression tests against a real Chromium:

```bash
TESTING=true ENVIRONMENT=production uv run pytest tests/unit/test_browser_identity.py -q
TESTING=true ENVIRONMENT=production uv run pytest tests/e2e/test_browser_connection_identity.py \
    tests/e2e/rbac/test_browser_connection_identity_rbac.py -q -m e2e --db=sqlite
```

Each was watched failing against a broken implementation: stealth patches removed
(2 fail), "always the first connection" (2 fail), sessions shared across connections
(1 fail).

## Loop B — live, a real model drives the tools

`tools/agent/browser_identity_live.py` starts two local sites and runs five turns in
one report through the real agent (Claude Haiku 5.5 in the recorded runs):

- **portal** refuses automated browsers: HTTP 403 when the user agent says
  `Headless`, and the figures load only when page script reports
  `navigator.webdriver` is not true.
- **wiki** shows the visitor's user agent, language and time zone.

```bash
tools/agent/boot_stack.sh --dev
cd backend
uv run python ../tools/agent/seed_org.py
ANTHROPIC_API_KEY=... uv run python ../tools/agent/setup_haiku_llm.py   # key via env only
uv run python ../tools/agent/browser_identity_live.py
```

DevBox: skip the first four lines; `source tools/agent/devbox_env.sh` first.

Before (backend change stashed) — `media/pr/browser-connection-identity/live-before.json`:

```
FAIL 1. plain connection is refused by the portal
       - the portal never saw a headless user agent (nothing was being refused)
FAIL 2. stealth on the same connection: the agent reads the figure
FAIL 3. two connections, one turn: each site gets its own identity
       - expected both sites to be visited (wiki=1, portal=0)
       - the wiki saw a user agent other than its connection's
FAIL 4. per-call viewport: the page renders its phone layout
       - the page did not render at 390px wide
FAIL 5. browser_extract with a query returns the buried passage
       - browser_extract was not called with a query
```

Step 1 fails on base for a reason worth reading: the portal was never reached at
all. The report has two browser connections and base only honours the first.

After — `live-after.json`, two consecutive runs green:

```
ok   1. plain connection is refused by the portal
ok   2. stealth on the same connection: the agent reads the figure
ok   3. two connections, one turn: each site gets its own identity
ok   4. per-call viewport: the page renders its phone layout
ok   5. browser_extract with a query returns the buried passage
```

What the two sites logged during step 3 (one agent turn):

```
wiki   /        Mozilla/5.0 (compatible; AcmeAnalyticsBot/1.0; +https://acme.example/bot) | de-DE
portal /orders  Mozilla/5.0 (X11; Linux x86_64) ... Chrome/158.0.0.0 Safari/537.36         | en-US,en;q=0.9
```

Step 2 also covers the edit path: stealth is switched on with
`PUT /api/connections/{id}` between two turns of the same report, and the next
`browser_navigate` uses a fresh browser with the new identity.

### UI layer

Driven with Playwright against the dev frontend (screenshots in
`media/pr/browser-connection-identity/`):

- create form, new "Browser identity" section — `form-before.png` / `form-after.png`,
  Hebrew/RTL `form-after-he.png`;
- an unknown time zone is refused in the form with the field named —
  `form-invalid-timezone.png` (`POST /api/data_sources` → 400, then 200 once corrected);
- the generic edit dialog shows the same fields under Advanced and saves them —
  `edit-dialog-advanced.png` (`PUT /api/connections/{id}` → 200);
- the live run in the chat — `chat-live-run.png`.

## The fix

- `BrowserConfig`: `user_agent`, `locale`, `timezone_id`, `viewport_width`,
  `viewport_height`, `stealth`, validated, flagged `ui:advanced`.
- `_browser_common.py`: `BrowserIdentity` / `BrowserConnection`,
  `browser_connections_for`, `connection_for_url`, `identity_from_config`; `open()`
  takes the connection, keeps one session per connection, applies the identity and
  stealth, and retires a session whose connection's identity changed.
- `browser_navigate`: resolves the connection by URL; passes `viewport`.
- `_browser_policy.py`: a session follows its own connection and stops working when
  that connection is detached.
- `browser_extract`: `focus_on_query`.
- `sandbox_helpers.py`: the `browser` helper in generated code opens on the
  connection that allows its first URL, with that connection's identity.
- `BrowserConnectionForm.vue` + ten locale catalogs.

## What this proves / regression notes

- A site observes exactly the identity an admin configured, in headers and in page
  script, and an unconfigured connection is unchanged.
- Stealth removes the tells a simple bot wall checks. It was **not** tested against
  commercial bot-detection services (this sandbox has no route to them); expect it
  to help with user-agent and `navigator.webdriver` checks and not with behavioural
  or IP-reputation scoring. It does not solve captchas, and `detect_block` still
  reports them.
- The allowlist interceptor and egress proxy are unchanged; the cross-connection
  test asserts a connection's browser cannot open another connection's site.
- A model-run loop is not deterministic. An earlier wording of step 2 ("do not
  retry") made the model answer from the previous turn without opening the browser;
  the prompt was changed, not the product.
- Dev-server note: uvicorn `--reload` hung at "Waiting for background tasks to
  complete" after a backend edit mid-session; restart the backend rather than
  waiting.
- Pre-existing and unrelated: the locale catalogs are not in sync with `en.json`
  (he -11 keys, es -31, the other seven -1810); the keys added here exist in all ten.
