# Access rules: ordinary T-SQL on Fabric and SQL Server connections

**Status:** verified on a live stack (SQL Server 2022 container, real model, synthetic data)
**Area:** `backend/app/data_sources/fabric_company_rls.py` (`_FIELDS`, `_validate`, `_label`),
`backend/app/ai/context/sections/tables_schema_section.py` (`_ACCESS_RULES_NOTE`)

## What was wrong

On a connection with access rules every query is parsed and checked against an
allowlist of SQL constructs before the row filter is added. The list was built
and tested with SQLite spellings. T-SQL parses into nodes it did not have, so
everyday queries were refused, and the refusal named the parser's node instead
of what the reader wrote:

| Reader wrote | Refusal shown |
|---|---|
| `WHERE name = N'...'` | `NATIONAL isn't supported` |
| `CAST(x AS decimal(18,2))`, `varchar(10)` | `DATATYPEPARAM isn't supported` |
| `CONVERT(...)`, `TRY_CONVERT(...)` | `CONVERT() isn't supported` |
| `ISNULL(a, 0)` | `IS NULL isn't supported` |
| `TRY_CAST(...)` | `SAFE isn't supported` |
| `EOMONTH`, `STRING_AGG`, `DATEFROMPARTS`, `DATEDIFF`, `CHARINDEX` | `LAST_DAY()`, `GROUP_CONCAT()`, `DATE_FROM_PARTS()`, `TIME_STR_TO_TIME()`, `STR_POSITION()` |

Any filter on non-Latin text needs `N'...'`, so on such a warehouse most agent
queries failed, and a published dashboard whose query had a sized cast could
not refresh.

## Loop

```bash
docker run -d --name bow-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD='<password>' -p 14330:1433 \
    mcr.microsoft.com/mssql/server:2022-latest          # plus msodbcsql18 on the host
export BOW_SANDBOX_MSSQL='{"host":"127.0.0.1","port":14330,"user":"sa","password":"<password>"}'
cd backend
BOW_ENCRYPTION_KEY=<fernet key> uv run python ../tools/agent/access_rules_tsql_live.py serve &   # backend :8000, EE license faked
uv run python ../tools/agent/access_rules_tsql_live.py seed     # admin, purchasing warehouse, connection, published rules
# an LLM (tools/agent/setup_custom_llm.py), an agent on the connection with its tables active
cd ../frontend && yarn dev &
```

The warehouse (`bow_purchasing_demo`, collation `Hebrew_CI_AS`): `dbo.purchase_orders`
(240 lines over 3 companies, text `line`/`seq`, Hebrew buyer names),
`dbo.suppliers` (Hebrew names), `dbo.user_companies` (the admin is granted
company 1). Rules: both tables filtered by `company_id` through the grant table.

Playwright signs in as the admin and asks in the chat UI, in Hebrew, for the
supplier's 10 latest purchase-order lines: order, line, buyer, date, amount
rounded to two digits, ordered by date and then by the line number as a number,
with a count of all rows found.

## Result

Same question, same model (GLM-5.4 through an OpenAI-compatible endpoint),
from `query_executions`:

| Code | Attempts | Refusals | Outcome |
|---|---|---|---|
| before | 6 | `SAFE` x3, `NATIONAL` x1 | answered only after dropping `TRY_CAST` and the name filter's `N'...'`; 1m 43s |
| after | 1 | none | `WHERE s.supplier_name = N'...'`, `TRY_CAST(line AS int)`, `COUNT(*) OVER ()`; 10 rows, all company 1 |

The statement sent to SQL Server (`protected_statement`) reads each table as
`(SELECT * FROM [dbo].[purchase_orders] AS [r] WHERE EXISTS(SELECT 1 FROM [dbo].[user_companies] AS [g] ...))`
with the reader's email bound: the filter is unchanged.

![The answer in the chat UI](../../media/pr/access-rules-tsql/after-chat.png)

A first run of the fix showed a second cause of wasted attempts: a table
written without its schema (`FROM suppliers`) got "Table suppliers isn't
available to you", four times, before the model qualified the name. That
refusal now ends with "Write table names with their schema (schema.table)."
for every unqualified name, real or not.

Live compiler check, the same queries with and without the rule
(`BOW_ACCESS_MSSQL` set to the container, `tests/integrations/test_live_access_connectors.py -k tsql_analytics`):
9 of 10 refused before; 10 of 10 return exactly the rows of an unprotected
query over the reader's company after.

## Not covered

- A real Fabric warehouse. The `fabric` dialect is checked at compilation
  only (unit tests); sqlglot writes `NVARCHAR(n)` as `VARCHAR(n)` for it, as
  Fabric has no `NVARCHAR`.
- The dashboard refresh UI. Its query goes through the same `protect_query`;
  the sized cast it failed on is in the live test.
