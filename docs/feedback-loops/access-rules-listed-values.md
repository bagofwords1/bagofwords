# Access rules: listed values per person

A customer asked for one-off row rules such as "show rows where ID = 2 to
x@x.com", with no entitlement (grant) table in the warehouse and no member
attribute to keep in sync. A connection rule now has a fourth row mode,
**List values per person**: the rule itself lists, line by line, which readers
(emails, groups, roles or any member property) see which values of its filter
column.

## Shape

```json
{"table": "orders", "company_column": "customer_id",
 "row_values": [
   {"readers": {"source": "user.email", "values": ["xavier@x.com"]}, "values": ["2"]},
   {"readers": {"source": "groups",     "values": ["Finance"]},      "values": ["3", "4"]}]}
```

- A reader sees the union of the values of every line that matches them.
- Anyone not listed sees no rows (fails closed), and a query is refused before
  it runs with the exact reason: *"You don't have access to any rows in orders:
  its access rule lists no customer_id values for you. Ask an admin to add you
  to the rule."*
- Readers match like a column limit's `AttributeMatch` (emails without case,
  groups and roles by name). Values are bound as parameters and compared
  byte-exactly, as attribute values are (`2` never matches `22`).
- Exclusive with `row_attribute` and the grant table's `source`; needs a filter
  column; no grant-table mapping is required.

Enforcement reuses the one compiler every protected connector goes through
(`protect_query` in `fabric_company_rls.py`), so SQLite, DuckDB, QVD,
PostgreSQL, SQL Server, Oracle and Fabric all get it.

## Sandbox run (sandbox-feedback-loop)

SQLite warehouse `orders(order_id, customer_id, product, amount)` with
customers 1, 2, 3, 4 and 22; members Xavier (listed for 2), Finn (in group
Finance, listed for 3, 4) and Yael (not listed). Rule built and published in
the UI (Manage connection → Access rules → orders → List values per person).

| Check | Result |
| --- | --- |
| Editor preview as Xavier | 2 rows, customer 2 only (orders 102, 103) |
| Editor preview as Finn | 2 rows, customers 3 and 4 |
| Editor preview as Yael / admin | 0 rows, "Not listed in this rule, so they see no rows." |
| Live policy (`GET company-policy`) | `row_values` stored as built |
| Chat as Xavier: `SELECT … FROM orders` (all 7 rows) | `create_data` success, 2 rows, both `customer_id = 2` |
| Chat as Yael: same query | refused with the exact reason above |
| Hebrew (RTL) | editor lays out correctly; value inputs stay LTR |

The chats used `tools/agent/stub_llm_live_access.py` (now with
`STUB_TABLES=orders`) because the sandbox's Anthropic key had no credit; the
agent loop, code sandbox, policy compiler and SQLite reads were real.

Tests: `backend/tests/unit/test_access_listed_values.py`,
`frontend/tests/unit/accessRules.mjs`.
