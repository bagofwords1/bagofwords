---
name: ui-evidence
description: Capture mandatory before/after screenshots (and videos/GIFs for flows) for any change touching UI/UX, and store them in Linear and the PR, never in git. Use whenever a change touches frontend/pages, components, layouts, or assets.
---

# UI Evidence — screenshots are mandatory for UI/UX changes

Any PR touching `frontend/{pages,components,layouts,assets}/**` must show what
changed visually: before/after screenshots, plus a GIF/video when the change is a
flow or animation. They go to Linear and the PR, never into git (see below). Only skip this for refactors
with zero visual effect — and say so explicitly in the PR description.

## Screenshots (always)

1. Boot + seed:
   ```bash
   tools/agent/boot_stack.sh
   cd backend && uv run python ../tools/agent/seed_org.py --demo
   export PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers   # cloud sandboxes
   ```
   Check `echo $BOW_SANDBOX_DEVBOX` first. If it is `1` (DevBox), skip all three
   lines: `bow-stack` already runs the stack (`bow-stack status`), the admin,
   org, LLM and demo data source are seeded, and Playwright browsers are in the
   default location (don't set `PLAYWRIGHT_BROWSERS_PATH`, never
   `playwright install`). Log in as the DevBox admin
   (`source tools/agent/devbox_env.sh` → `$BOW_EMAIL` / `$BOW_PASSWORD`).
   For the **before** shot, `git stash` / `git stash pop` is enough (HMR picks
   it up, there is no prod build to redo); for another ref use
   `bow-stack switch <ref>` rather than `git checkout`.
2. Capture **before** (on the base branch or with your change stashed) and
   **after** — same page, same viewport:
   ```bash
   mkdir -p /tmp/ui-evidence && cd frontend
   node ../tools/agent/capture.mjs http://localhost:3000/<page> /tmp/ui-evidence/before.png
   # apply change / unstash, rebuild if prod mode:
   node ../tools/agent/capture.mjs http://localhost:3000/<page> /tmp/ui-evidence/after.png
   ```
   For authenticated pages, log in once with a throwaway Playwright script and
   `context.storageState({ path: '/tmp/ui-evidence/state.json' })`, then pass `--state /tmp/ui-evidence/state.json`.
3. For RTL-sensitive work, capture `he` as well as `en` (set the locale via
   the picker in `/settings/general` or the `X-Locale` header).

## Videos / GIFs (for flows, animations, drag-drop, streaming UI)

Static shots can't show a flow. Record one:

```bash
node ../tools/agent/capture.mjs http://localhost:3000/<page> /tmp/ui-evidence/flow.webm --video 10
# or drive a multi-step flow in a throwaway spec with recordVideo, then:
ffmpeg -i /tmp/ui-evidence/flow.webm -vf "fps=10,scale=960:-1:flags=lanczos" /tmp/ui-evidence/flow.gif
```

## Where the evidence goes: never in git

This repo is public, and a deleted file stays in its history. Never commit or push
a screenshot, GIF or video, not even to a branch you clean up later. Capture into a
scratch folder outside the repo (`media/pr/` is gitignored as a safety net).

1. **Linear, when it is connected.** Upload each file (`PrepareFileUpload`, then
   `PUT` the bytes) and put the before/after images in a document on the team, in
   its "Feedback loops" folder. Name the document after the PR title. Files over
   10 MB may be refused: trim or shrink them.
2. **The person you work for.** Send them the files and the Linear document link in
   your reply. They can drag the images into the PR description on GitHub, which
   hosts them outside the repo. Agents have no API for that upload.
3. **The PR description.** Linear images are private and don't render on GitHub, and
   Linear links don't belong in public PRs. Describe the change in words instead:

```markdown
## UI changes
| | Before | After |
|---|---|---|
| <page or control> | <what the user saw> | <what they see now> |

Screenshots: captured (en, he), shared with the maintainers.
```

If Linear isn't connected, do steps 2 and 3 and say so. Write "captured" only for
shots you took.

Rules:
- Keep each image < 1 MB where possible (GIFs < 5 MB — trim fps/scale, not length).
- Never capture screens containing real credentials, tokens, or customer data —
  seeded sandbox data only.
