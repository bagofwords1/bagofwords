# Feedback Loop — organization branding ("each customer with their own look")

**Status: IMPLEMENTED and VERIFIED (2026-12-18).** Loop A passes on SQLite;
Loop B ran through the real UI against the **production build**, as an admin
and as a member, in **English and Hebrew**; Loop C proves an unbranded
workspace is pixel-identical to before.

The claim validated here: an admin can give their workspace its own colours,
fonts, home page picture and text from Settings → Branding; every member sees
it, in their own language and direction; nothing an admin can enter makes the
app unreadable or reaches the page as markup; and an organization that sets
nothing renders exactly as it did. Design: `docs/design/org-branding.md`.

The demo brand is made up — "Goji Holdings". Its logo and skyline are drawn by
`tools/agent/branding_fixtures.mjs` at run time; no image is committed.

## The change

| Piece | Where |
|---|---|
| Theme schema, validation, storage, picture upload | `backend/app/schemas/org_theme_schema.py`, `backend/app/services/org_theme_service.py` |
| Routes (`/organization/theme`, `/organization/theme/background`, `/general/background/{key}`) | `backend/app/routes/organization_settings.py`, `backend/app/routes/branding.py` |
| Groundwork: `blue` and Nuxt UI `primary` read `--bow-accent-*`; font stack reads `--bow-font-sans` | `frontend/tailwind.config.ts`, `app.config.ts`, `assets/css/tokens.css` |
| Colour maths and stylesheet builder (pure) | `frontend/utils/brandTheme.ts` |
| Bundled fonts (lazy chunks) | `frontend/utils/brandFonts.ts` |
| State, painting, forced colour mode, cached first paint | `frontend/composables/useBrandTheme.ts`, `frontend/plugins/brand-theme.client.ts` |
| Settings page with live preview | `frontend/pages/settings/branding.vue`, `components/settings/BrandColorField.vue` |
| Home page, sidebar tagline, locked appearance picker | `frontend/pages/index.vue`, `layouts/default.vue`, `components/UserProfileModal.vue` |
| Strings, 10 locales | `locales/*.json` (`branding.*`, `errors.theme.*`) |

## Loop A — deterministic (no browser, no external services)

```bash
cd backend && export TESTING=true ENVIRONMENT=production
uv run pytest tests/unit/test_org_theme.py tests/e2e/test_organization_theme.py \
  -m "e2e or not e2e" --db=sqlite -q -n 4
cd ../frontend && node --test tests/unit/brandTheme.mjs
```

Observed: backend `81 passed`; frontend `18 pass, 0 fail`.

What they pin down:

- **Backend** — defaults mean "no branding"; a saved theme reads back as
  saved, normalized; non-hex colours, a background outside Dark, and a
  background too light for text are refused with a localizable code; unknown
  fonts, locales and over-long text are refused; control and bidi-override
  characters never survive; every member reads the theme, only
  `manage_settings` writes it; the generic settings writer cannot set it; a
  picture is re-encoded, scaled, replaced and deleted; SVG, GIF, HTML and
  mislabeled files are refused; the picture route serves only stored
  pictures; one organization's theme never reaches another.
- **Frontend** — for 16 seed colours × 4 page colours the accent ramp keeps
  600-on-white ≥ 4.5, 500-on-white ≥ 3.6, 400-on-page ≥ 4.5 and is monotonic;
  for every page colour the server accepts, the neutral ramp keeps headings,
  body, muted text (≥ 4.5) and placeholders (≥ 3) readable; the default theme
  produces an empty stylesheet; every starter theme is one the server would
  accept and changes the look and nothing else; a hostile theme (`}*{display:none}`,
  `url(...)`, `</style>`) produces no CSS at all, and a valid one produces
  only `--variable: value` declarations.

**Every test was shown able to fail.** Each mutation below was applied, the
named test failed, and the file was restored:

| Mutation | Result |
|---|---|
| `theme` removed from `PROTECTED_CONFIG_KEYS` | 1 failed |
| `@requires_permission` removed from `PUT /organization/theme` | 1 failed |
| `BACKGROUND_MIN_CONTRAST = 1` | 5 failed |
| Serve the uploaded bytes instead of the re-encoded JPEG | 3 failed |
| Let an update set `background_url` | 2 failed |
| Keep control / bidi characters in text | 5 failed |
| Drop the accent's 500-on-white guard | 1 failed (`#ffff00`) |
| Drop the accent's 400-on-page guard | 1 failed (`#ff0066` on `#363636`) |
| Dim the neutral ramp's light end | 1 failed |
| Write the font name into the stylesheet as typed | 1 failed |

## Loop B — the real UI, production build, English and Hebrew

```bash
tools/agent/boot_stack.sh                      # backend :8000 + production frontend :3000
cd backend && uv run python ../tools/agent/seed_org.py --demo --invite member@example.com
cd .. && node tools/agent/branding_ui.mjs /tmp/branding-loop --reset
```

Observed: **`141/141 checks passed`**, with and without `--reset`. The script
draws the demo logo and picture itself, into its output directory.

The script opens Settings → Branding from the admin sidebar and fills the form
the way an admin would. What it asserts, by layer:

| Layer | Checks |
|---|---|
| Starter themes | Seven are offered; a light one previews at once and is marked as in use; Default is the stock look; Midnight fills accent, background, both fonts, corners and appearance; editing a colour unmarks it and restoring it marks it again. |
| Logo and name | The name is printed beside the logo by default; turning it off removes it from the sidebar, enlarges the logo within 156×48 and gives it the name as alt text; members see the same in both languages. |
| Form | Background is disabled outside Dark; text that is not a colour, and a background too light for text, are flagged, block Save and are not previewed; unsaved edits survive the picture upload; a Hebrew greeting reads right to left in its field; switching the text language shows that language's text. |
| Preview | The draft is painted for the admin (`<html data-bow-brand>`, `.dark`, `--color-gray-900: 11 11 13`, the accent no longer blue, Heebo at the head of the font stack, rounder corners) while `GET /organization/theme` still returns the stock theme. |
| HTTP | `PUT` 200; 14 fields read back from the API; a member's `PUT` is 403. Trace in `api.jsonl`. |
| Home, en + he, admin + member | Direction, sidebar side, greeting with the reader's first name, subtitle, footer, tagline, page colour `rgb(11, 11, 13)`, heading and body fonts actually loaded (`document.fonts.check`), the picture drawn, kept on its right side, and **mirrored in Hebrew only**, greeting centred, no console errors. |
| Reload | With the theme request held back, the first paint is already branded (from this browser's cached copy). |
| Profile | The appearance picker is locked, shows Dark, and says the organization set it. A member whose system preference is light still gets dark. |
| Signed out | The sign-in page is stock, even in a browser that has a cached theme. |
| Reset | Dialog → `DELETE` 200 → document stock again, cache gone, API `customized: false`, picture 404. |

Database, read directly after the run:

```
organization_settings.config->theme =
  mode=dark accent=#c9a46b background=#0b0b0d font=heebo heading_font=frank-ruhl-libre
  radius=round tagline="Goji · AI Technology"
  home: focus=right mirror_rtl=true greeting/subtitle/footer = {en, he}
audit_logs: settings.theme_updated, settings.theme_background_uploaded, settings.theme_reset
uploads/branding: exactly 1 picture for the organization after 8 uploads and 7 resets
```

Also checked by hand on the production build: phone width (390px) in both
languages, no horizontal overflow; user menu, profile dialog and command
palette under the brand; a second brand (teal accent, sharp corners, Rubik) in
light, dark and "member's choice".

## Loop C — backward compatibility, pixel for pixel

```bash
node tools/agent/branding_shots.mjs /tmp/before --report <report id>   # before the change
node tools/agent/branding_shots.mjs /tmp/after  --report <report id>   # after it, unbranded
python3 tools/agent/branding_diff.py /tmp/before /tmp/after --tolerance 0.2
```

30 captures: 7 pages (home, reports, a report, dashboards, agents, two
settings pages) × English and Hebrew × light and dark, plus sign-in. The clock
is pinned and animation is off, so captures repeat. Two captures of the same
build differ by at most 0.16% of pixels (activity dots, the dev-tools badge),
which is the noise floor the tolerance sits just above.

| Compared with the stock baseline | Result |
|---|---|
| After the groundwork alone (variable-backed `blue`, `primary`, font stack) | **30/30 unchanged** |
| After the whole change, branding reset | **22/30 unchanged**; the other 8 are the two settings pages × 4, and differ only by the new "Branding" entry in the admin sidebar (confirmed on the marked diff) |

## Loop D — does the theme reach everything?

```bash
node tools/agent/branding_leaks.mjs /tmp/leaks.json --report <report id> [--locale he]
```

With a brand that sets both an accent and a page colour, no element of the
shell should still compute to a stock Tailwind blue or dark grey. The scan
reads colour, background and border of every visible element on 13 pages.

| Run | Result |
|---|---|
| First | 12 pages clean; the report page had 20 elements on stock greys |
| After the fixes below | **0 on all 13 pages, in English and in Hebrew** |

## Defects the loops found, and their fixes

1. **Custom greeting, subtitle and footer were start-aligned**, not centred
   like the stock greeting — `v-text-dir` start-aligns its text. Now
   `dir="auto"` on those three leaves. (Loop B screenshots; now asserted.)
2. **Stylesheet literals for dark greys did not follow the page colour** —
   table headers, inline code, the turn navigator. 71 literals in 19 files
   now read `rgb(var(--color-gray-N, <same value>))`: identical unbranded
   (Loop C), themed when branded. (Loop D.)
3. **Chat table toolbar icons were #374151 on the dark page (1.7:1) in any
   dark appearance** — a pre-existing bug: markstream-vue's own
   `.markstream-vue .text-gray-700` outranks Nuxt UI's `dark:text-gray-200`.
   Fixed in `components/markdown/ChatTable.vue`. (Loop D.)
4. **The heading font landed on 11–12px group labels** marked up as headings.
   The rule now skips `.text-xs` / `.text-2xs`.
5. **Editing `tailwind.config.ts` killed `nuxt dev`**
   (`ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX`): Node's type stripping rejects the
   `<Partial<Config>>{…}` assertion form. Now `{…} as Partial<Config>`.

## Sandbox notes

- uvicorn `--reload` hung at "Waiting for background tasks to complete" after
  backend edits, as the skill warns — and after an edit under `backend/tests`
  too, which the watcher also covers. The symptom from the browser is a
  sign-in page that never renders. Restart the process tree, leave the WAL.
- `yarn build` in a working directory that had alternated between `nuxt dev`
  and earlier builds exited 1 twice, after "Nitro server built", when Nitro's
  size report hit a symlink loop under `.output/server/node_modules/.nitro`
  (`ELOOP`). The server bundle it had produced ran fine, and a fresh checkout
  of the same commit — like a fresh checkout of the base commit — builds to
  "Build complete". Leftover state, not the code; build from a clean tree.
- `frontend/tests/unit/*.mjs`: 20 files fail in this container with
  `React is not defined` (artifact tests). An untouched checkout of the base
  commit fails 21 — the same set plus one flake — so it is the sandbox, not
  this change. The suite needs CI to say more.
- `tests/i18n/locale-sweep.spec.ts`: 30 passed. Catalogue drift: unchanged
  (91 keys added to all ten catalogues). `scripts/check-contrast.mjs`: holds.
- No LLM is involved in this feature; the sandbox's provider had no credit and
  none of these loops needs one.

## Not covered

- Browsers other than Chromium.
- A light page colour: not supported (see "Limits" in the design doc).
- Generated dashboards, emails and PDF exports keep their own look by design.
- Object storage backends (S3/Azure): the picture goes through the same
  `storage.apersist` / `aensure_local` / `adiscard` calls as the icon, but
  only the local backend was exercised.
