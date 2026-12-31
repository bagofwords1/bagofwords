# Freshdesk connector

`freshdesk` connects a Freshdesk account, live. The agent analyses tickets **as
tables** and works on one ticket **with tools**.

| | |
|---|---|
| Client | `backend/app/data_sources/clients/freshdesk_client.py` |
| Schemas | `FreshdeskConfig`, `FreshdeskCredentials` in `backend/app/schemas/data_sources/configs.py` |
| Registry | `"freshdesk"` in `backend/app/schemas/data_source_registry.py` |
| Mock server | `tools/freshdesk/mock_server.py` (`--port 8899`) |
| Tests | `backend/tests/unit/test_freshdesk_client.py`, `backend/tests/e2e/test_freshdesk.py` |

## Setting it up

1. **Subdomain**: `acme` for `acme.freshdesk.com`. A pasted address of the account
   works too; a custom support address does not, because the API is not served there.
2. **API key**: in Freshdesk, profile picture > Profile settings > View API key.
   The key reads what its agent can see, so use one with the ticket scope you mean to share.
3. **Tables** (optional): a subset to expose. **Max rows** per query: 5000 by default, up to 30000.

### Whose key is used

- `system_only`: everyone reads with the connection's key. Tools that change
  something are refused.
- `user_required` (needs an Enterprise license): each member saves their own key.
  It is checked before it is stored, and Freshdesk shows changes as made by that member.

## Tables

`tickets` (with the account's custom fields), `conversations`, `contacts`,
`companies`, `agents`, `groups`, `products`, `time_entries`,
`satisfaction_ratings`, `survey_answers`, `ticket_fields`.

What Freshdesk itself leaves out, and what the connector does about it:

| Freshdesk limit | Here |
|---|---|
| Lists only 30 days of tickets by default | A period is sent; without one the result says "last 30 days" |
| Archives closed tickets after 120 idle days | A notice when the period reaches that far back |
| 300 pages per list, 300 results per search | Refused, with how to narrow the query |
| Agent and group names need a key that may read them | Ids are returned, with a notice |
| Request limit per minute, by plan | Waits as Freshdesk asks, then says the limit was reached |

## Tools

| Tool | Default | Needs own key |
|---|---|---|
| `get_ticket`, `search_knowledge_base`, `get_article` | on, allowed | no |
| `add_private_note`, `update_ticket` | off, asks first | yes |
| `reply_to_ticket`, `create_ticket` (may email the customer) | off, asks first | yes |

Turn them on under Manage connection > Tools. A change is sent once and never
retried: if the connection drops, the agent is told it may or may not have been made.

## Trying it without an account

```bash
cd backend
uv run python ../tools/freshdesk/mock_server.py --port 8899
BOW_FRESHDESK_BASE_URL=http://localhost:8899 uv run python main.py
```

`BOW_FRESHDESK_BASE_URL` sends every Freshdesk request to that address, keys
included. It is for tests only; leave it unset in a deployment.
