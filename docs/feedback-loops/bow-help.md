# The agent answers questions about BOW itself (`bow_help`)

**Goal.** "How do I schedule this?" or "why can't I add a connection?" gets an
answer from BOW's own docs, with a link, that fits what the person asking is
allowed to do. Before, the agent guessed menus from general knowledge.

## How it works

| Piece | Where |
|---|---|
| Docs copy, downloaded by the image build (not committed) | `scripts/sync_bow_docs.py` → `backend/app/ai/bow_docs/docs.jsonl` |
| Section search over it | `backend/app/ai/bow_docs/__init__.py` |
| Where it is offered, prompt text, permission verdict | `backend/app/ai/bow_help.py` |
| The tool | `backend/app/ai/tools/implementations/bow_help.py` |
| Its row in the chat | `frontend/components/tools/BowHelpTool.vue` |

Offered only in the web app, in chat and training, when the org setting
`enable_bow_help` is on (the default) and the docs file exists.

## Reproduce

```bash
tools/agent/boot_stack.sh --dev            # also downloads the docs
cd backend && uv run python ../tools/agent/seed_org.py --demo --invite member@example.com
ANTHROPIC_API_KEY=... uv run python ../tools/agent/setup_haiku_llm.py
```

Ask as the admin, then as the member: "How do I add a Snowflake connection?".
Then switch **BOW Help** off in Settings → AI Settings → Agent capabilities and
ask again to see the old behaviour. Evidence: `media/pr/bow-help/`.

## What the loop changed

1. **Permissions as a line in every prompt did not work.** A small model still
   gave a member steps they could not follow, even with the line moved next to
   the docs. Now the model names the action (`wants_to`) and code answers
   allowed / not allowed from the real permissions.
2. **The first version of that refused people wrongly.** "Share a dashboard
   with my team" was matched to "manage members". An explicit `everyday_work`
   choice fixed it: 16 of 16 questions (8 allowed, 8 not, English and Hebrew)
   got the right verdict.
3. Search returned nothing for "what is BOW?" and ranked lists of related links
   as answers; both fixed.

## Known limits

- The answer is as good as the docs. They have no page on the web search
  setting or dark mode, and the Slack page says Settings → Integrations while
  the app's menu says Channels.
- The model often opens with "I'll check the documentation first". It folds
  away with the finished run.
- For a plain "what is…" question the model sometimes adds that the person
  lacks permission, though nobody asked. True, just unneeded.
