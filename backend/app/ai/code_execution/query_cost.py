"""Cost of a query on the customer's database, judged before it is sent.

The read-only guard (`sql_guard`) decides whether a statement *may* run. This
module is about what running it costs the source: a statement can be a correct
read and still re-run a five-table join once per reference, sort the same rows
three times and spill to tempdb for a quarter of an hour. A dashboard step is
re-run on every refresh, so one such statement is a standing load on a
production server that is not ours.

Two things live here, on purpose in one place so they cannot drift apart:

  * **the rules the coder is given** (`general_prompt_rules`,
    `dialect_prompt_rules`), picked by the SQL dialect of each connection in
    the call;
  * **the static check of the final SQL** (`lint`), which reads the statement
    with sqlglot and names the shapes those rules forbid. It never touches the
    database.

A finding is `heavy` (a shape that multiplies work on the engine it runs on) or
`advisory` (worth a second look, often legitimate). Only heavy findings make
the code loop ask for a rewrite, and only once per run (see
`StreamingCodeExecutor.generate_and_execute_stream_v2`): the check is advice
with teeth, not a gate. Saved code that is re-run (a dashboard refresh, a
scheduled run) is never refused; its findings are recorded on the query's
timing entry.

All of it sits behind the organization setting `enable_query_cost_check`
(`enabled`), which is off by default.

Nothing here raises on SQL it cannot read: a parser gap means "no findings".
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

HEAVY = "heavy"
ADVISORY = "advisory"

# Engines that run inside BOW (a cached table, a file): the query costs the
# customer's database nothing.
_IN_PROCESS = frozenset({"duckdb", "sqlite"})
# A non-recursive CTE is not stored: every reference runs its body again.
# (PostgreSQL, MySQL and Oracle materialize a CTE that is referenced twice.)
_CTE_RERUN = frozenset({"tsql", "fabric", "bigquery", "clickhouse"})
_TSQL = frozenset({"tsql", "fabric"})
# Row stores that answer joins and filters from an index on the bare column.
_INDEXED = frozenset({"tsql", "postgres", "mysql", "oracle"})
# Engines that run a correlated scalar subquery once per outer row.
_ROW_ENGINES = _INDEXED | {"fabric"}

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?$")
_SHOWN = 3


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    message: str
    # The same finding without anything the statement carries as a value (a
    # literal, an expression with its arguments), for an organization that
    # keeps data from the LLM: the statement may hold values an earlier query
    # returned. Names only functions, columns and CTEs.
    private_message: str | None = None

    def text(self, show_values: bool = True) -> str:
        return self.message if show_values or self.private_message is None else self.private_message


class QueryCostError(Exception):
    """A generated query was held back because of its shape; nothing was sent.

    Fixable: the message says what to change, and the code loop feeds it to
    the next attempt without counting it against the retry budget.
    """

    def __init__(self, findings: Iterable[Finding], message: str | None = None, *, show_values: bool = True):
        self.findings = list(findings)
        super().__init__(message if message is not None else feedback(self.findings, show_values=show_values))

    @classmethod
    def from_message(cls, message: str) -> QueryCostError:
        """The same refusal, rebuilt from its recorded text."""
        return cls([], message)


SETTING = "enable_query_cost_check"


def enabled(organization_settings: Any) -> bool:
    """The org's "Query cost check" switch (`enable_query_cost_check`). Off by
    default, and off when there are no settings or they cannot be read: with
    it off nothing in this module is used and queries run as written."""
    if organization_settings is None:
        return False
    try:
        return bool(organization_settings.get_config(SETTING).value)
    except Exception:
        return False


def dialect_of(client: Any) -> str | None:
    """The sqlglot dialect of a client's SQL, or None when it has none."""
    from app.ai.code_execution.client_profiles import guard_profile

    try:
        profile = guard_profile(getattr(client, "_original", client))
    except Exception:
        return None
    if profile is None or profile.kind != "sql":
        return None
    return profile.dialect


def blocking(findings: Iterable[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == HEAVY]


def feedback(findings: Iterable[Finding], show_values: bool = True) -> str:
    """What the coder's next attempt reads. With `show_values` off ("Allow LLM
    to see data" off) no finding quotes a value from the statement."""
    findings = list(findings)
    lines = [
        "Query not sent: its shape would put heavy load on the source database. "
        "Rewrite it so that none of these remain (split the work into several smaller "
        "queries and combine them in pandas when one statement cannot avoid them):"
    ]
    lines += [f"- {f.text(show_values)}" for f in findings if f.severity == HEAVY]
    advisory = [f for f in findings if f.severity == ADVISORY]
    if advisory:
        lines.append("Also check:")
        lines += [f"- {f.text(show_values)}" for f in advisory]
    return "\n".join(lines)


def lint_client(client: Any, statement: Any) -> list[Finding]:
    """Findings for a statement about to be sent to `client`. Never raises."""
    if not isinstance(statement, str):
        return []
    try:
        return lint(statement, dialect_of(client))
    except Exception:
        return []


def lint(sql: str, dialect: str | None) -> list[Finding]:
    """Read one statement and name the expensive shapes in it."""
    if not dialect or dialect in _IN_PROCESS or not isinstance(sql, str) or not sql.strip():
        return []
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return []
    if tree is None or not isinstance(tree, exp.Query):
        return []

    findings: list[Finding] = []
    if dialect in _CTE_RERUN:
        findings += _repeated_ctes(tree, exp)
    if dialect in _ROW_ENGINES:
        findings += _correlated_select_subqueries(tree, exp)
    if dialect in _TSQL:
        findings += _tsql_functions(sql, dialect, tree, exp)
    if dialect in _INDEXED:
        findings += _wrapped_join_keys(tree, exp, dialect)
        findings += _wrapped_filter_columns(tree, exp, dialect)
    findings += _distinct_over_joins(tree, exp)
    findings += _date_literals(tree, exp)
    return findings


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------

def _names(items: list[str]) -> str:
    shown = ", ".join(items[:_SHOWN])
    return shown + (f" and {len(items) - _SHOWN} more" if len(items) > _SHOWN else "")


def _cte_is_cheap(body, exp) -> bool:
    """One table, filtered: reading it twice is two index seeks, not a plan
    problem. Anything that joins, sorts, groups or nests is not cheap: an
    ORDER BY (with TOP or not) sorts the table again at every reference."""
    if not isinstance(body, exp.Select):
        return False
    if any(body.args.get(k) for k in ("joins", "group", "distinct", "order")):
        return False
    if any(True for _ in body.find_all(exp.AggFunc, exp.Window)):
        return False
    return not any(node is not body for node in body.find_all(exp.Select, exp.SetOperation))


def _repeated_ctes(tree, exp) -> list[Finding]:
    with_ = tree.args.get("with_") or tree.args.get("with")
    if with_ is None or with_.args.get("recursive"):
        return []
    ctes = {cte.alias_or_name.lower(): cte for cte in with_.expressions if cte.alias_or_name}
    if not ctes:
        return []
    direct: dict[str, int] = dict.fromkeys(ctes, 0)
    inside: dict[str, dict[str, int]] = {name: {} for name in ctes}
    for table in tree.find_all(exp.Table):
        name = (table.name or "").lower()
        if name not in ctes or table.args.get("db") or table.args.get("catalog"):
            continue
        owner = table.find_ancestor(exp.CTE)
        owner_name = owner.alias_or_name.lower() if owner is not None and owner.alias_or_name else None
        if owner_name in ctes and owner_name != name:
            inside[owner_name][name] = inside[owner_name].get(name, 0) + 1
        elif owner_name != name:
            direct[name] += 1

    # How many times each body really runs: a CTE read twice by a CTE that is
    # itself read three times runs six times.
    runs: dict[str, int] = {}

    def run_count(name: str, seen: frozenset = frozenset()) -> int:
        if name in runs:
            return runs[name]
        total = direct[name]
        for owner, uses in inside.items():
            if name in uses and owner not in seen:
                total += uses[name] * run_count(owner, seen | {name})
        runs[name] = total
        return total

    repeated = []
    for name, cte in ctes.items():
        count = run_count(name)
        if count > 1 and not _cte_is_cheap(cte.this, exp):
            repeated.append(f"{cte.alias_or_name} ({count}x)")
    if not repeated:
        return []
    return [Finding(
        "repeated_cte", HEAVY,
        f"CTE read more than once: {_names(repeated)}. This engine does not store a CTE's "
        "result; it runs the CTE's joins and sorts again at every reference. Read it once: "
        "restructure so one reference is enough (aggregate in a single pass, e.g. STRING_AGG "
        "with GROUP BY), or run it as its own query and reuse the DataFrame in pandas.",
    )]


def _own_sources(select, exp) -> set[str]:
    return {t.alias_or_name.lower() for t in select.find_all(exp.Table, exp.Subquery) if t.alias_or_name}


def _qualifiers(select, exp) -> set[str]:
    """The table names the columns inside `select` are qualified with."""
    names = {col.table.lower() for col in select.find_all(exp.Column) if col.table}
    # In some T-SQL constructs (a subquery ending in FOR XML ... .value())
    # sqlglot leaves `alias.column` as a bare Dot of two identifiers.
    for dot in select.find_all(exp.Dot):
        if isinstance(dot.this, exp.Identifier) and isinstance(dot.expression, exp.Identifier):
            names.add(dot.this.name.lower())
    return names


def _correlated_select_subqueries(tree, exp) -> list[Finding]:
    hits = 0
    for outer in tree.find_all(exp.Select):
        for projection in outer.expressions:
            for inner in projection.find_all(exp.Select):
                if inner.find_ancestor(exp.Select) is not outer:
                    continue  # judged with its own enclosing SELECT
                sources = _own_sources(inner, exp)
                if any(q not in sources for q in _qualifiers(inner, exp)):
                    hits += 1
    if not hits:
        return []
    return [Finding(
        "correlated_select_subquery", HEAVY,
        f"{hits} correlated subquer{'y' if hits == 1 else 'ies'} in a SELECT list: it runs once per "
        "output row. Join to a grouped subquery instead, or aggregate in the same GROUP BY.",
    )]


def _tsql_functions(sql: str, dialect: str, tree, exp) -> list[Finding]:
    import sqlglot

    try:
        words = [(t.text or "").upper() for t in sqlglot.tokenize(sql, read=dialect)]
    except Exception:
        return []
    findings = []
    if any(words[i:i + 3] == ["FOR", "XML", "PATH"] for i in range(len(words))):
        findings.append(Finding(
            "for_xml_path", HEAVY,
            "FOR XML PATH string concatenation: it re-reads its source per group and sorts in tempdb. "
            "Use STRING_AGG(col, ', ') in the GROUP BY query (SQL Server 2017+), or return the rows "
            "and concatenate in pandas (groupby + ', '.join).",
        ))
    if any(words[i] == "FORMAT" and words[i + 1] == "(" for i in range(len(words) - 1)):
        findings.append(Finding(
            "format_function", HEAVY,
            "FORMAT(): a CLR call per row, and display formatting does not belong in SQL. "
            "Return the raw date/number; the visualization layer formats it.",
        ))
    return findings


def _wraps_column(node, exp, dialect: str, *, casts: bool) -> bool:
    """`node` is a function, cast or COLLATE applied to a column."""
    if isinstance(node, exp.Paren):
        return _wraps_column(node.this, exp, dialect, casts=casts)
    if isinstance(node, exp.Collate):
        return node.find(exp.Column) is not None
    if isinstance(node, (exp.Cast, exp.TryCast)):
        return casts and node.find(exp.Column) is not None
    if isinstance(node, exp.Func) and not isinstance(node, (exp.AggFunc, exp.Window)):
        return node.find(exp.Column) is not None
    return False


def _value_free(node, exp, dialect: str) -> str:
    """`node` (a wrapped column) as its function and the columns it reads,
    without its other arguments: `COALESCE on a.name`, never the fallback."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Collate):
        kind = "COLLATE"
    elif isinstance(node, (exp.Cast, exp.TryCast)):
        kind = "CAST"
    elif isinstance(node, exp.Anonymous):
        kind = str(node.name).upper()
    else:
        kind = node.sql_name()
    columns = sorted({c.sql(dialect=dialect) for c in node.find_all(exp.Column)})
    return f"{kind} on {', '.join(columns)}"


def _conjuncts(condition, exp):
    if isinstance(condition, exp.And):
        yield from _conjuncts(condition.left, exp)
        yield from _conjuncts(condition.right, exp)
    elif isinstance(condition, exp.Paren):
        yield from _conjuncts(condition.this, exp)
    elif condition is not None:
        yield condition


def _wrapped_join_keys(tree, exp, dialect: str) -> list[Finding]:
    wrapped, shapes = [], []
    for join in tree.find_all(exp.Join):
        for term in _conjuncts(join.args.get("on"), exp):
            if not isinstance(term, exp.EQ):
                continue
            for side in (term.left, term.right):
                if _wraps_column(side, exp, dialect, casts=True):
                    wrapped.append(side.sql(dialect=dialect))
                    shapes.append(_value_free(side, exp, dialect))
    if not wrapped:
        return []
    advice = (
        "The engine can no longer use the column's index and scans the table for every join. Join on "
        "the bare columns; to map a code to a label from a small lookup table, fetch the lookup in its "
        "own small query and map it in pandas."
    )
    return [Finding(
        "function_on_join_key", HEAVY,
        f"Function, cast or COLLATE on a join key: {_names(wrapped)}. {advice}",
        f"Function, cast or COLLATE on a join key: {_names(shapes)}. {advice}",
    )]


def _wrapped_filter_columns(tree, exp, dialect: str) -> list[Finding]:
    wrapped, shapes = [], []
    comparisons = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Between, exp.Like)
    for where in tree.find_all(exp.Where):
        for term in _conjuncts(where.this, exp):
            if not isinstance(term, comparisons):
                continue
            subject = term.this
            others = [v for k, v in term.args.items() if k != "this" and isinstance(v, exp.Expression)]
            # Compared with another column it is a join in disguise or a row
            # test; only "f(column) <op> constant" hides an index.
            if any(o.find(exp.Column) is not None for o in others):
                continue
            if _wraps_column(subject, exp, dialect, casts=False):
                wrapped.append(subject.sql(dialect=dialect))
                shapes.append(_value_free(subject, exp, dialect))
    if not wrapped:
        return []
    advice = (
        "Compare the bare column with a computed range instead (e.g. `col >= start AND col < end`) "
        "so an index can be used."
    )
    return [Finding(
        "function_on_filter_column", ADVISORY,
        f"Function or COLLATE on a filtered column: {_names(wrapped)}. {advice}",
        f"Function or COLLATE on a filtered column: {_names(shapes)}. {advice}",
    )]


def _distinct_over_joins(tree, exp) -> list[Finding]:
    for select in tree.find_all(exp.Select):
        if select.args.get("distinct") and len(select.args.get("joins") or []) >= 2:
            return [Finding(
                "distinct_over_joins", ADVISORY,
                "SELECT DISTINCT over several joins: if it is there to remove rows a join multiplied, "
                "fix the join (EXISTS, or aggregate before joining) instead of sorting the result.",
            )]
    return []


def _date_literals(tree, exp) -> list[Finding]:
    for term in tree.find_all(exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between):
        if term.find_ancestor(exp.Where) is None or not isinstance(term.this, exp.Column):
            continue
        for literal in term.find_all(exp.Literal):
            if literal.is_string and _ISO_DATE.match(literal.this or ""):
                advice = (
                    "in a filter: this code is saved and re-run, so a relative ask must be computed at "
                    "run time (see the Time filters rules). Keep a literal only when the user named "
                    "that fixed date."
                )
                return [Finding(
                    "date_literal", ADVISORY,
                    f"Literal date '{literal.this}' {advice}",
                    f"Literal date {advice}",
                )]
    return []


# --------------------------------------------------------------------------
# Prompt rules
# --------------------------------------------------------------------------

def general_prompt_rules() -> str:
    """Engine-independent query-cost rules; the same text for every call, so
    it can sit in the cached system half of the prompt."""
    return """**Query cost — every query runs on the customer's own database, and saved code is re-run on every dashboard refresh. A correct query that overloads their server is a failure:**
        - Filter first: put the most selective conditions (date range, status, EXISTS against a log/event table) in the first step that reads the big table, before any join or aggregation.
        - Read each large table or intermediate result once. Do not reference the same expensive CTE or subquery several times, and do not join a large result to itself to concatenate or count.
        - No correlated subqueries in the SELECT list; join to a grouped subquery or aggregate in the same GROUP BY.
        - Join and filter on bare columns: no functions, casts or COLLATE around a join key or a filtered column (compare the column to a computed range instead).
        - Do not use DISTINCT to hide a join that multiplies rows; fix the join (EXISTS, or aggregate before joining).
        - Small code-to-label lookup tables: fetch them in their own small query and map in pandas rather than joining them through expressions.
        - When one statement would need any of the above, split it: several small queries on the same connection, combined in pandas, beat one statement the source cannot plan well.
        - A query that breaks these rules may be held back before it runs; the reason comes back to you and you rewrite it."""


_DIALECT_RULES = {
    "tsql": """SQL Server (T-SQL):
          * A CTE is NOT stored: every reference re-runs its joins. Reference an expensive CTE once.
          * String concatenation per group: STRING_AGG(col, ', ') in the GROUP BY query. Never FOR XML PATH, never a correlated subquery per row.
          * Never FORMAT() (a slow CLR call per row; the chart layer formats). Return the raw value.
          * No COLLATE, CAST/CONVERT or functions on join keys or filtered columns: they disable the index. CAST(col AS date) on a filter is the one exception.
          * Row limits are TOP n, not LIMIT.""",
    "postgres": """PostgreSQL:
          * A function or cast on a filtered or joined column disables its index (`WHERE created_at::date = ...`, `LOWER(email) = ...`); compare the bare column to a range.
          * A correlated subquery in the SELECT list runs per row; use a join to a grouped subquery or LATERAL with LIMIT.
          * Prefer EXISTS over IN (subquery) / DISTINCT + JOIN to test for related rows.""",
    "mysql": """MySQL / MariaDB:
          * A function on a filtered or joined column disables its index (`DATE(created_at) = ...`); compare the bare column to a range.
          * Correlated subqueries in the SELECT list run per row; join to a grouped derived table instead.
          * Join columns must have the same type and collation; never cast or COLLATE a join key.""",
    "oracle": """Oracle:
          * A function on a filtered or joined column disables its index (`TRUNC(created) = ...`, `TO_CHAR(...) = ...`); compare the bare column to a date range.
          * Use LISTAGG for string concatenation per group, in the GROUP BY query.
          * Row limits are FETCH FIRST n ROWS ONLY.""",
    "snowflake": """Snowflake:
          * Select only the columns you need (columnar storage: SELECT * scans every column).
          * Filter on the table's date/clustering column with a bare-column range so micro-partitions are pruned; a function around that column prevents pruning.
          * Aggregate in SQL; do not pull raw fact rows to aggregate in pandas.""",
    "bigquery": """BigQuery (billed by bytes scanned):
          * Select only the columns you need; never SELECT * on a fact table.
          * Always filter on the partition column with a bare-column range (LIMIT does not reduce bytes scanned).
          * A CTE referenced several times is executed once per reference; reference an expensive CTE once.""",
    "clickhouse": """ClickHouse:
          * Select only the columns you need and filter on the leading ORDER BY / partition key columns.
          * A CTE referenced several times is executed once per reference.""",
}
_DIALECT_RULES["fabric"] = _DIALECT_RULES["tsql"]
_DIALECT_RULES["redshift"] = _DIALECT_RULES["snowflake"].replace(
    "Snowflake:", "Redshift:").replace("clustering column", "sort key").replace("micro-partitions", "blocks")
for _name in ("databricks", "spark", "athena", "trino", "presto"):
    _DIALECT_RULES[_name] = (
        f"{_name.capitalize()}:\n"
        "          * Select only the columns you need; never SELECT * on a fact table.\n"
        "          * Always filter on the partition column with a bare-column range so partitions are pruned.\n"
        "          * Aggregate in SQL; do not pull raw fact rows to aggregate in pandas."
    )


def dialect_prompt_rules(ds_clients: Any) -> str:
    """Engine-specific cost rules for the connections in this call, keyed by
    client key. Empty when no connection has rules of its own."""
    by_dialect: dict[str, list[str]] = {}
    for key, client in (ds_clients or {}).items():
        dialect = dialect_of(client)
        if dialect in _DIALECT_RULES:
            by_dialect.setdefault(dialect, []).append(str(key))
    if not by_dialect:
        return ""
    blocks = []
    for dialect, keys in by_dialect.items():
        blocks.append(f"        - {_DIALECT_RULES[dialect]}\n          (applies to: {', '.join(keys)})")
    return "**Query cost rules for the engines in this request:**\n" + "\n".join(blocks)
