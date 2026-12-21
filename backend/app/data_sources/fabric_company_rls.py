"""Compile a deliberately bounded subset of Fabric SELECTs against live company grants."""
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Annotated, Literal

import sqlglot
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlglot import exp
from sqlglot.errors import ErrorLevel
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.tokens import TokenType

from app.data_sources.fast.rls import Identity, resolve_source

_IDENT = r"[A-Za-z_][A-Za-z0-9_]{0,127}"
Identifier = Annotated[str, Field(pattern=rf"^{_IDENT}$")]
# One part of a table name as the warehouse spells it: anything but control
# characters (`Sales-2024`, `Sales 2024`, `2024_sales`, non-ASCII). The policy
# never pastes a name into SQL text: it builds quoted identifiers
# (`table_expression`), so the quoting, not the characters, keeps it safe.
_PART = r"[^\x00-\x1f\x7f]{1,256}"
_SCHEMA_PART = r"[^\x00-\x1f\x7f.]{1,256}"
# `schema.table` (split at the first dot, so a table name may hold dots) or,
# on SQLite/DuckDB, `table`.
_TABLE_NAME = rf"(?:{_SCHEMA_PART}\.{_PART}|{_SCHEMA_PART})"
TableName = Annotated[str, Field(pattern=rf"^{_TABLE_NAME}$")]
# Lists that are only compared against the catalog (hidden tables, the inventory).
CatalogName = TableName


AttributeSource = Annotated[str, Field(pattern=r"^(?:user\.email|groups|roles|(?:profile|custom)\.[A-Za-z][A-Za-z0-9_.-]{0,63})$")]


# Engines whose relations are named without a schema: the policy and the agent
# use the indexed name (`sales`), optionally qualified with the engine's own
# `main` schema, and identifiers compare case-insensitively.
FLAT_DIALECTS = frozenset({"sqlite", "duckdb"})


def _rule_key(name: str, dialect: str) -> str:
    return name.lower() if dialect in FLAT_DIALECTS else name


class PolicyMappingError(ValueError):
    """Safe to show the administrator. Contains only identifiers from their mapping."""


class PolicyRefusal(ValueError):
    """A query the compiler refused before anything ran. Safe to show the reader.

    The message only names things from the reader's own SQL text (a function, a
    table, a column) or says that access is missing. It never carries values
    from the warehouse: errors raised while the database runs a query can echo
    row values, so those keep the generic message (see clients/_protected_sql.py).
    """

    retryable = False

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Refused by access rules: {reason}")


def require_policy_columns(table, schema, columns):
    if not schema:
        raise PolicyMappingError(f"Could not find the mapped table {table}.")
    for name in columns:
        if name and name not in schema:
            raise PolicyMappingError(f"Choose an existing column on {table}. The mapping refers to {name}.")


class AttributeMatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: AttributeSource
    values: Annotated[tuple[str, ...], Field(min_length=1, max_length=256)]


def _matches(readers: "AttributeMatch", identity: Identity) -> bool:
    mine = resolve_source(readers.source, identity)
    if readers.source == "user.email":
        return bool({v.casefold() for v in mine} & {v.casefold() for v in readers.values})
    return bool(set(mine) & set(readers.values))


MAX_ROW_VALUE_ENTRIES = 200
RowValue = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f\x7f]+$")]


class RowValueGrant(BaseModel):
    """One entry of a rule's listed values: the readers it names see the rows
    whose filter column holds one of `values`.

    The admin types the values in the rule itself, so a one-off ("x@x.com sees
    customer 2") needs neither a grant table in the warehouse nor a member
    attribute. Values are bound as parameters and compared byte-exactly, like
    an attribute's values; readers are matched as a column limit matches them
    (emails without case, groups and roles by name).
    """
    model_config = ConfigDict(extra="forbid", frozen=True)
    readers: AttributeMatch
    values: Annotated[tuple[RowValue, ...], Field(min_length=1, max_length=256)]


class TableGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    table: TableName
    # None: the table is allowed with no row filter (every reader sees every
    # row). Columns can still be limited. While a policy is live, a table
    # with no rule at all stays unavailable.
    company_column: Identifier | None = None
    source: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    row_attribute: AttributeSource | None = None
    # Listed values: rows whose filter column holds a value listed for one of
    # the reader's entries. An empty list shows nobody any row.
    row_values: Annotated[tuple[RowValueGrant, ...], Field(max_length=MAX_ROW_VALUE_ENTRIES)] | None = None
    # A configured projection is closed to new source columns. None on a
    # column grants every authenticated reader of the row access to that field.
    columns: dict[Identifier, tuple[str, ...] | AttributeMatch | None] | None = None

    @model_validator(mode="after")
    def validate_projection(self):
        if sum(bool(x) for x in (self.row_attribute, self.source, self.row_values is not None)) > 1:
            raise ValueError("Choose one row rule source")
        if self.company_column is None and (self.row_attribute or self.source or self.row_values is not None):
            raise ValueError("Choose the column that filters rows")
        if self.columns is not None and len({c.casefold() for c in self.columns}) != len(self.columns):
            raise ValueError("Column names must be unique")
        return self

    @property
    def uses_grant_table(self) -> bool:
        return self.company_column is not None and not self.row_attribute and self.row_values is None

    def listed_values(self, identity: Identity | None) -> list[str]:
        """The values listed for `identity` across this rule's entries, in order."""
        if identity is None or not self.row_values:
            return []
        out: list[str] = []
        for entry in self.row_values:
            if _matches(entry.readers, identity):
                out.extend(entry.values)
        return list(dict.fromkeys(out))

    def visible_columns(self, employee: str, identity: Identity | None = None) -> list[str] | None:
        if self.columns is None:
            return None
        return [column for column, readers in self.columns.items()
                if readers is None or (isinstance(readers, tuple) and employee.casefold() in
                                       {email.casefold() for email in readers})
                or (isinstance(readers, AttributeMatch) and identity and _matches(readers, identity))]


class DefaultRule(BaseModel):
    """One rule for every table of the connection that has a filter column.

    A table with one of `filter_columns` (the first that matches, ignoring case)
    shows the rows whose value in it is granted to the reader in the grant
    table. A table with none of them is hidden, or shows every row when
    `without_column` is "all_rows". Explicit per-table rules (`tables`) and
    `hidden` override it. It is resolved against the indexed catalog each time
    a reader is bound (`expand_policy`), so tables indexed later are covered.
    """
    model_config = ConfigDict(extra="forbid", frozen=True)
    filter_columns: Annotated[tuple[Identifier, ...], Field(min_length=1, max_length=8)]
    without_column: Literal["hidden", "all_rows"] = "hidden"
    # Tables the admin keeps hidden whatever the default would do.
    hidden: Annotated[tuple[CatalogName, ...], Field(max_length=50000)] = ()

    @model_validator(mode="after")
    def distinct_names(self):
        if len({c.casefold() for c in self.filter_columns}) != len(self.filter_columns):
            raise ValueError("Filter column names must be unique")
        if len({t.casefold() for t in self.hidden}) != len(self.hidden):
            raise ValueError("Each hidden table must be listed once")
        return self


MAX_ROW_EXEMPTIONS = 100


class RowExemption(BaseModel):
    """A user, group or role that sees every row of every table the policy
    filters by rows.

    Matched by id only, never by name or email: a renamed group, or an
    identity-provider group synced under the same name, must not inherit a
    bypass. An id that no longer exists matches nobody, so a deleted principal
    closes instead of opening.

    Rows only. Column limits, hidden tables, tables without a rule and the
    grant table apply to an exempt reader exactly as to anyone else, and the
    reader still needs the verified identity every protected read needs.
    """
    model_config = ConfigDict(extra="forbid", frozen=True)
    principal_type: Literal["user", "group", "role"]
    principal_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class CompanyPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    grants_table: TableName | None = None
    grant_principal: AttributeSource = "user.email"
    employee_column: Identifier | None = None
    company_column: Identifier | None = None
    source_column: Identifier | None = None
    tables: tuple[TableGrant, ...] = ()
    default_rule: DefaultRule | None = None
    row_exemptions: Annotated[tuple[RowExemption, ...], Field(max_length=MAX_ROW_EXEMPTIONS)] = ()

    @model_validator(mode="after")
    def distinct_tables(self):
        if not self.tables and self.default_rule is None:
            raise ValueError("Add a rule for at least one table, or a default rule")
        if len({(e.principal_type, e.principal_id) for e in self.row_exemptions}) != len(self.row_exemptions):
            raise ValueError("Each exception must be listed once")
        names = [item.table.casefold() for item in self.tables]
        if len(set(names)) != len(names) or (self.grants_table or "").casefold() in names:
            raise ValueError("Each protected table must be distinct from the grant table")
        if self.default_rule is not None and {t.casefold() for t in self.default_rule.hidden} & set(names):
            raise ValueError("A table with its own rule can't also be hidden")
        lookups = [item for item in self.tables if item.uses_grant_table]
        if lookups or self.default_rule is not None:
            if not all((self.grants_table, self.employee_column, self.company_column)):
                raise ValueError("Entitlement rules need a complete grant table mapping")
            columns = [name.casefold() for name in (self.employee_column, self.company_column, self.source_column) if name]
            if len(set(columns)) != len(columns):
                raise ValueError("Choose distinct grant columns")
            if any(bool(item.source) != bool(self.source_column) for item in lookups):
                raise ValueError("A resource type column and its per-table values must be configured together")
            if self.source_column and len({item.source for item in lookups}) != len(lookups):
                raise ValueError("Each protected table requires its own source value")
        return self


def row_exemption(policy: CompanyPolicy, identity: Identity | None) -> RowExemption | None:
    """The exception that lets `identity` see every row, or None.

    Only a resolved workspace member can match: an anonymous or system identity
    (no user id) never does, whatever the list says.
    """
    exemptions = getattr(policy, "row_exemptions", ())
    if not exemptions or identity is None or not identity.user_id:
        return None
    for exemption in exemptions:
        pid = exemption.principal_id
        if exemption.principal_type == "user" and pid == str(identity.user_id):
            return exemption
        if exemption.principal_type == "group" and pid in identity.group_ids:
            return exemption
        if exemption.principal_type == "role" and pid in identity.role_ids:
            return exemption
    return None


TableStatus = Literal["rule", "default", "all_rows", "hidden", "excluded", "conflict", "lookup", "none"]


@dataclass(frozen=True)
class Expansion:
    """A policy with its default rule resolved against one catalog.

    `policy.tables` holds the explicit rules followed by the derived ones, so
    the query compiler, column limits and catalog filters work unchanged.
    `status` says where each catalog table's access comes from:

    rule      an explicit per-table rule
    default   filtered by the default rule (its column in `filter_column`)
    all_rows  no filter column, and the default shows such tables in full
    hidden    no filter column, and the default hides such tables
    excluded  the admin hid it from the default rule
    conflict  the default can't apply safely (needs an explicit rule)
    lookup    the grant table itself (never readable)
    none      no default rule and no explicit rule
    """
    policy: "CompanyPolicy"
    status: dict = dataclass_field(default_factory=dict)
    filter_column: dict = dataclass_field(default_factory=dict)


def split_table_name(name: str) -> tuple[str | None, str]:
    """(schema, table) of a policy table name; the schema is None when unqualified."""
    schema, dot, table = name.partition(".")
    return (schema, table) if dot else (None, name)


def short_table_name(name: str) -> str:
    return split_table_name(name)[1]


def table_expression(name: str, dialect: str) -> exp.Table:
    """A policy table name as a table reference with quoted identifiers.

    Never parse the name as SQL (`exp.to_table`): `dbo.Sales-2024` would read
    as an expression. SQLite and DuckDB name their tables in `main`."""
    schema, table = ("main", name) if dialect in FLAT_DIALECTS else split_table_name(name)
    return exp.Table(this=exp.to_identifier(table, quoted=True),
                     db=exp.to_identifier(schema, quoted=True) if schema is not None else None)


def select_all_sql(name: str, dialect: str, limit: int | None = None) -> str:
    query = exp.select("*").from_(table_expression(name, dialect))
    if limit is not None:
        query = query.limit(limit)
    return query.sql(dialect=dialect, identify=True)


_TABLE = re.compile(rf"^{_TABLE_NAME}$")


def expand_policy(policy: CompanyPolicy, catalog: Mapping[str, Iterable[str]], *, fold: bool = False,
                  qualified: bool = True) -> Expansion:
    """Resolve `policy.default_rule` against `catalog` (table name -> column names).

    `fold`: table names compare without case (SQLite). `qualified`: rules need
    schema-qualified names (every connector but SQLite). Fails closed: a table
    the default can't describe safely gets no derived rule, so it stays hidden.
    """
    key = (lambda n: n.casefold()) if fold else (lambda n: n)
    explicit = {key(r.table) for r in policy.tables}
    grants = key(policy.grants_table) if policy.grants_table else None
    status: dict[str, str] = {}
    chosen: dict[str, str] = {}
    rule = policy.default_rule
    if rule is None:
        for name in catalog:
            status[name] = "lookup" if key(name) == grants else "rule" if key(name) in explicit else "none"
        return Expansion(policy, status, chosen)

    hidden = {key(n) for n in rule.hidden}
    wanted = [c.casefold() for c in rule.filter_columns]
    # Grant-table rows are matched on the table's source value: an explicit
    # rule's value and a derived one (the table's short name) must not collide,
    # or one table's grants would open another.
    taken = {r.source for r in policy.tables if r.uses_grant_table and r.source}
    by_source: dict[str | None, list[tuple[str, str]]] = {}
    derived: list[TableGrant] = []
    for name in sorted(catalog):
        k = key(name)
        if k == grants:
            status[name] = "lookup"
        elif k in explicit:
            status[name] = "rule"
        elif k in hidden:
            status[name] = "excluded"
        elif not _TABLE.fullmatch(name) or (qualified and "." not in name) or (not qualified and "." in name):
            status[name] = "conflict"
        else:
            present = {str(c).casefold(): str(c) for c in catalog[name] or () if c}
            column = next((present[w] for w in wanted if w in present), None)
            if column is None:
                if rule.without_column == "all_rows":
                    derived.append(TableGrant(table=name))
                    status[name] = "all_rows"
                else:
                    status[name] = "hidden"
                continue
            if not re.fullmatch(_IDENT, column):
                status[name] = "conflict"
                continue
            chosen[name] = column
            source = short_table_name(name) if policy.source_column else None
            by_source.setdefault(source, []).append((name, column))
    for source, entries in by_source.items():
        clash = source is not None and (len(entries) > 1 or source in taken)
        for name, column in entries:
            if clash:
                status[name] = "conflict"
                continue
            derived.append(TableGrant(table=name, company_column=column, source=source))
            status[name] = "default"
    expanded = policy.model_copy(update={"tables": tuple(policy.tables) + tuple(derived)})
    return Expansion(expanded, status, chosen)


# Validate populated argument slots too. Some SQL modifiers are scalar strings
# on otherwise allowed nodes, so checking node classes alone isn't sufficient.
_FIELDS = {
    "select": "expressions from joins where group having order limit distinct with",
    "table": "this db alias", "from": "this", "column": "this table",
    "identifier": "this quoted", "literal": "this is_string", "star": "",
    "tablealias": "this", "alias": "this alias", "join": "this side kind on",
    "subquery": "this alias", "cte": "this alias", "with": "expressions",
    "union": "this expression distinct with", "distinct": "expressions",
    "fetch": "direction count limit_options", "limitoptions": "rows",
    "limit": "expression", "group": "expressions", "order": "expressions",
    "ordered": "this desc nulls_first", "count": "this big_int",
    "in": "this expressions query", "between": "this low high", "null": "",
}
for _name in "where having paren not sum avg min max exists".split():
    _FIELDS[_name] = "this"
for _name in "eq neq gt gte lt lte is and or".split():
    _FIELDS[_name] = "this expression"
# Scalar work on columns the rewrite has already filtered. None of these can
# name another table or read outside the statement; unknown functions still
# arrive as `anonymous` and stay refused (readfile, load_extension, json_each,
# pragma_*, OPENROWSET, dblink ...), so new functions are opt-in.
# OFFSET stays refused: with it SQLite stops using an automatic index for the
# grant lookup and checks every grant row for every source row (180s+ on 1M rows).
_FIELDS["join"] += " using"
_FIELDS.update({
    "boolean": "this",
    "add": "this expression", "sub": "this expression", "mul": "this expression",
    "div": "this expression typed safe", "mod": "this expression", "neg": "this",
    "dpipe": "this expression safe", "concat": "expressions safe coalesce",
    "case": "this ifs default", "if": "this true false",
    "like": "this expression escape", "ilike": "this expression escape",
    "cast": "this to", "trycast": "this to", "datatype": "this expressions",
    "coalesce": "this expressions", "nullif": "this expression",
    "greatest": "this expressions", "least": "this expressions",
    "round": "this decimals", "floor": "this decimals", "ceil": "this decimals", "abs": "this",
    "upper": "this", "lower": "this", "trim": "this expression position", "length": "this",
    "substring": "this start length", "left": "this expression", "right": "this expression",
    "replace": "this expression replacement",
    "timetostr": "this format", "date": "this", "tsordstotimestamp": "this", "tsordstodate": "this",
    "currentdate": "", "currenttimestamp": "", "year": "this", "month": "this", "day": "this",
    "extract": "this expression", "datetrunc": "this unit", "timestamptrunc": "this unit",
    "datediff": "this expression unit", "dateadd": "this expression unit", "var": "this",
    "stddev": "this", "stddevpop": "this", "stddevsamp": "this", "variance": "this",
    "window": "this partition_by order spec over", "windowspec": "kind start start_side end end_side",
    "rownumber": "", "rank": "expressions", "denserank": "expressions", "percentrank": "expressions",
    "ntile": "this", "lag": "this offset default", "lead": "this offset default",
    "firstvalue": "this", "lastvalue": "this",
})
# T-SQL spellings of the same scalar work, as sqlglot parses them for Fabric and
# SQL Server: N'text' (`national`), a type's length or precision
# (`datatypeparam`), CONVERT/TRY_CONVERT (`convert`; its target type is a
# `datatype`, so `_CAST_TYPES` applies), TRY_CAST (`safe`), ISNULL (`coalesce`
# with `is_null`), and DATEDIFF, which wraps its operands in `timestrtotime`.
# Like the list above, none can name a table or read outside the statement.
_FIELDS["trycast"] += " safe"
_FIELDS["coalesce"] += " is_null"
# STRING_AGG(...) WITHIN GROUP (ORDER BY ...) hangs the aggregate on the ORDER.
_FIELDS["order"] += " this"
_FIELDS.update({
    "national": "this", "datatypeparam": "this expression",
    "convert": "this expression style safe strict", "timestrtotime": "this",
    "datefromparts": "year month day", "lastday": "this unit",
    "groupconcat": "this separator", "strposition": "this substr position",
    "stuff": "this start length expression", "concatws": "expressions safe coalesce",
    "repeat": "this times", "space": "this", "reverse": "this", "translate": "this from to",
    "numbertostr": "this format", "unicode": "this",
    "sign": "this", "sqrt": "this", "pow": "this expression", "ln": "this", "exp": "this",
    "log": "this expression",
})
_ALLOWED = {name: set(fields.split()) for name, fields in _FIELDS.items()}
# Bare keywords (`var`) render verbatim, so only date parts may appear, and only
# as the unit of a date function.
_DATE_PARTS = {"year", "quarter", "month", "week", "day", "dayofweek", "dayofyear", "dow", "doy",
               "isoweek", "hour", "minute", "second", "millisecond", "microsecond", "epoch",
               "yy", "yyyy", "qq", "mm", "wk", "dd", "hh", "mi", "ss"}
_DATE_PART_PARENTS = (exp.Extract, exp.DateTrunc, exp.TimestampTrunc, exp.DateDiff, exp.DateAdd)
# Casting to an object type can probe the catalog (Postgres `'pg_shadow'::regclass`).
_CAST_TYPES = {"INT", "BIGINT", "SMALLINT", "TINYINT", "DECIMAL", "NUMERIC", "FLOAT", "DOUBLE", "REAL",
               "VARCHAR", "NVARCHAR", "CHAR", "NCHAR", "TEXT", "DATE", "DATETIME", "DATETIME2",
               "TIMESTAMP", "BOOLEAN", "BIT", "MONEY", "SMALLMONEY", "TIME", "SMALLDATETIME",
               "TIMESTAMPTZ", "UNIQUEIDENTIFIER"}
# Functions sqlglot has no node for. They parse as `anonymous` and render under
# the name the reader typed, so each is opted in by name: scalar, no table or
# file argument, nothing read from outside the statement's own columns.
_SCALAR_FUNCTIONS = {"GETUTCDATE", "ISNUMERIC", "PATINDEX", "CHOOSE", "NCHAR", "STR"}
# sqlglot's names for arguments a reader can't be expected to recognise.
_CLAUSES = {"safe": "The TRY_ form of {name}", "style": "A style argument to {name}", "pivots": "PIVOT",
            "options": "OPTION (...)", "into": "SELECT INTO", "laterals": "LATERAL", "hint": "A query hint",
            "hints": "A table hint", "sample": "TABLESAMPLE"}
_CONSTRUCTS = {"lateral": "LATERAL", "unnest": "UNNEST", "pivot": "PIVOT", "into": "SELECT INTO",
               "tablesample": "TABLESAMPLE", "command": "this statement", "national": "An N'...' string",
               "datatypeparam": "A type length or precision", "collate": "COLLATE",
               "withingroup": "WITHIN GROUP", "values": "VALUES", "jsonextract": "A JSON function",
               "jsonextractscalar": "A JSON function", "parameter": "A @variable",
               "sessionparameter": "A @@system variable"}


def _label(node, dialect=None):
    """How the reader wrote it: the function name in their dialect, or the construct.

    sqlglot names functions after its own canonical form (EOMONTH is LAST_DAY,
    STRING_AGG is GROUP_CONCAT), so render the node back in the reader's
    dialect and take the name from that."""
    if isinstance(node, exp.Anonymous):
        return f"{str(node.name).upper()}()"
    if node.key in _CONSTRUCTS:
        return _CONSTRUCTS[node.key]
    if isinstance(node, exp.Func):
        try:
            written = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(", node.sql(dialect=dialect))
        except Exception:
            written = None
        return f"{written.group(1).upper() if written else node.sql_name()}()"
    return node.key.upper()


def _unsupported(what):
    return PolicyRefusal(f"{what} isn't supported on a connection with access rules. Rewrite the query without it.")


def _param_position(node, query_params):
    """Where a reader's `:name` may stand, or None. Only in WHERE, and only as:
    `col <op> :p` ("compare"), `col IN :p` ("in_list": a list, expanded to one
    bind per item), `col IN (:p, ...)` ("in_item": one value each) or
    `:p IS [NOT] NULL` ("is_null": decided at compile time, nothing bound)."""
    if not isinstance(node, exp.Placeholder) or node.name not in query_params \
            or not node.find_ancestor(exp.Where):
        return None
    parent = node.parent
    if isinstance(parent, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
        if parent.expression is node and isinstance(parent.this, exp.Column):
            return "compare"
    elif isinstance(parent, exp.In) and isinstance(parent.this, exp.Column):
        if parent.args.get("field") is node:
            return "in_list"
        if node in (parent.expressions or []):
            return "in_item"
    elif isinstance(parent, exp.Is) and parent.this is node and isinstance(parent.expression, exp.Null):
        return "is_null"
    return None


def _misplaced_param(node, query_params):
    """A reader's parameter outside the positions `_param_position` allows."""
    name = node.name
    if name not in query_params:
        return PolicyRefusal(f"Parameter :{name} isn't declared on this query. Declare it, or remove it from the SQL.")
    return PolicyRefusal(
        f"Parameter :{name} can't be used there on a connection with access rules. Use it only in WHERE, "
        f"against a column: column = :{name} (or <>, <, >), column IN :{name}, or :{name} IS NULL.")


def _validate(tree, query_params=(), dialect=None):
    for node in tree.walk():
        if _param_position(node, query_params):
            continue
        if isinstance(node, exp.Placeholder):
            raise _misplaced_param(node, query_params)
        fields = _ALLOWED.get(node.key)
        # `col IN :p`: sqlglot hangs a bare placeholder on In.field.
        if isinstance(node, exp.In) and node.args.get("field") is not None:
            field = node.args["field"]
            if _param_position(field, query_params) == "in_list":
                fields = fields | {"field"}
            elif isinstance(field, exp.Placeholder):
                raise _misplaced_param(field, query_params)
            else:
                raise _unsupported("IN without parentheses")
        if fields is None and isinstance(node, exp.Anonymous) and isinstance(node.this, str) \
                and node.this.upper() in _SCALAR_FUNCTIONS:
            fields = {"this", "expressions"}
        if fields is None:
            raise _unsupported(_label(node, dialect))
        clause = next((k for k, v in node.args.items()
                       if k not in fields and v is not None and v != [] and v is not False), None)
        if clause is not None:
            # An allowed node with an unsupported clause (OFFSET, QUALIFY, ...): name the clause.
            name = _label(node, dialect) if isinstance(node, exp.Func) else node.key.upper()
            raise _unsupported(_CLAUSES.get(clause, clause.replace("_", " ").upper()).format(name=name))
        if isinstance(node, exp.Var) and not (
                (str(node.this).lower() in _DATE_PARTS and isinstance(node.parent, _DATE_PART_PARENTS))
                # VARCHAR(MAX)
                or (str(node.this).lower() == "max" and isinstance(node.parent, exp.DataTypeParam))):
            raise _unsupported(node.this)
        if isinstance(node, exp.DataType) and node.this.name not in _CAST_TYPES:
            raise _unsupported(f"Casting to {node.this.name}")
        if isinstance(node, exp.Identifier) and not re.fullmatch(_PART, node.name):
            raise ValueError("Unsupported identifier")
        if isinstance(node, exp.Literal) and not node.is_string and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", node.this):
            raise ValueError("Unsupported numeric literal")
        if isinstance(node, exp.Join) and (node.side not in ("", "LEFT", "RIGHT", "FULL")
                                           or node.kind not in ("", "INNER", "OUTER", "CROSS")):
            raise ValueError("Unsupported join")


def _odbc_bindings(statement, values, expected_count):
    """Emit positional ODBC parameters in final SQL order, including hoisted CTEs."""
    tokens = sqlglot.tokenize(statement, read="fabric")
    parts, bindings = [], []
    offset = 0
    for index, token in enumerate(tokens):
        if token.token_type != TokenType.PARAMETER:
            continue
        name = tokens[index + 1]
        if name.token_type != TokenType.VAR or name.text not in values or name.start != token.end + 1:
            raise ValueError("Unclassified policy binding")
        parts.extend((statement[offset:token.start], "?"))
        bindings.append(values[name.text])
        offset = name.end + 1
    if len(bindings) != expected_count:
        raise ValueError("Incomplete policy binding")
    parts.append(statement[offset:])
    return "".join(parts), tuple(bindings)


def _exact_text(value, dialect):
    # Explicit binary collation keeps case and accents significant even in a
    # warehouse using a linguistic, case-insensitive default.
    # A terminator also distinguishes trailing blanks under T-SQL equality.
    if dialect == "tsql":
        # Compare Unicode before applying the older non-UTF8 binary collation.
        value = exp.cast(value, "NVARCHAR(MAX)", dialect="tsql")
    terminated = exp.Anonymous(this="CONCAT", expressions=[value, exp.Literal.string("|")])
    return exp.Collate(this=terminated, expression=exp.Var(this="Latin1_General_100_BIN2_UTF8" if dialect == "fabric" else "Latin1_General_100_BIN2"))


def _native_guid_match(table_name, key, allowed, bind, dialect):
    # Only native GUIDs have case-insensitive identity. Check the live column
    # type in this statement so changing a GUID key to text restores exact matching.
    guids = [value.upper() for value in allowed if re.fullmatch(
        r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value
    )]
    if not guids:
        return None
    schema, table = split_table_name(table_name)
    metadata = exp.select(exp.Literal.number(1)).from_("INFORMATION_SCHEMA.COLUMNS")
    for field, value in (("TABLE_SCHEMA", schema), ("TABLE_NAME", table),
                         ("COLUMN_NAME", key.name), ("DATA_TYPE", "uniqueidentifier")):
        name = _exact_text(exp.column(field), dialect)
        metadata = metadata.where(name.eq(_exact_text(exp.Literal.string(value), dialect)))
    canonical_key = _exact_text(exp.Upper(this=key.copy()), dialect)
    matches = canonical_key.isin(*[_exact_text(bind(value), dialect) for value in guids])
    return exp.and_(exp.Exists(this=metadata), matches)


def preview_projection(schema, rule, employee, identity, checked_column):
    """Order the sample by the row key, then physical column order, after CLS."""
    allowed = rule.visible_columns(employee, identity)
    permitted = set(allowed) if allowed is not None else None
    visible = [name for name in schema if permitted is None or name in permitted]
    first = [rule.company_column] if rule.company_column in visible else []
    if checked_column in visible:
        selected = dict.fromkeys([*first, checked_column])
    else:
        selected = dict.fromkeys([*first, *visible[:4]])
    return len(visible), tuple(selected)[:4]


# Interactive runs (the agent, code and query previews) get a reason when the
# reader has no access. Dashboards, saved-query runs and exports keep returning
# an empty result: their viewers see an empty chart, as they always have.
_EXPLAIN_SOURCES = {"agent", "agent_eval", "entity_code_preview", "query_preview"}


def explains_no_access() -> bool:
    from app.data_sources.query_tag import current_query_tag
    return current_query_tag().get("source") in _EXPLAIN_SOURCES


def explain_no_access(sql, policy, identity, dialect, has_grant):
    """Called before a protected query runs. If a table in it gives this reader
    nothing at all (no grant rows, or no value for the property the rule
    matches), refuse with that reason instead of answering "0" or an empty
    result that looks like missing data."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return
    if row_exemption(policy, identity) is not None:
        return
    rules = {_rule_key(r.table, dialect): r for r in policy.tables}
    for table in tree.find_all(exp.Table):
        key = table.name.lower() if dialect in FLAT_DIALECTS else f"{table.db}.{table.name}"
        rule = rules.get(key)
        if rule is None or rule.company_column is None:
            continue
        if rule.row_values is not None:
            if not rule.listed_values(identity):
                raise PolicyRefusal(f"You don't have access to any rows in {rule.table}: its access rule lists no "
                                    f"{rule.company_column} values for you. Ask an admin to add you to the rule.")
        elif rule.row_attribute:
            if rule.row_attribute != "user.email" and not (identity and resolve_source(rule.row_attribute, identity)):
                why = {"groups": "you aren't in any group", "roles": "you have no role assigned"}.get(
                    rule.row_attribute, f"your {rule.row_attribute.split('.', 1)[-1]} isn't set")
                raise PolicyRefusal(f"You don't have access to any rows in {rule.table}: {why}. "
                                    "Ask an admin to set it up.")
        elif not has_grant(rule):
            raise PolicyRefusal(f"You don't have access to any rows in {rule.table}: the grant table has no "
                                "entries for you. Ask an admin to grant access.")


def _refuse_hidden_columns(tree, filters, employee, identity):
    """Name a hidden column before anything runs, instead of letting the database
    fail on the narrowed projection. Hidden and nonexistent columns get the same
    message, so the refusal doesn't confirm that a hidden column exists."""
    protected = {id(ref): rule for ref, rule in filters}
    for scope in traverse_scope(tree):
        sources = scope.selected_sources
        aliases = ({e.alias for e in scope.expression.expressions if isinstance(e, exp.Alias)}
                   if isinstance(scope.expression, exp.Select) else set())
        for column in scope.columns:
            # `ORDER BY total` names an output alias, not a source column; a column
            # inside an alias's own definition is always a source column.
            refers_to_alias = column.name in aliases and column.find_ancestor(exp.Alias) is None
            if column.table:
                entry = sources.get(column.table)
            elif len(sources) == 1 and not refers_to_alias:
                entry = next(iter(sources.values()))
            else:
                continue
            if entry is None or id(entry[0]) not in protected:
                continue
            rule = protected[id(entry[0])]
            visible = rule.visible_columns(employee, identity)
            if visible is not None and column.name.casefold() not in {v.casefold() for v in visible}:
                raise PolicyRefusal(f"Column {column.name} in {rule.table} isn't available to you.")


def protect_query(sql: str, policy: CompanyPolicy, employee: str | None, *, identity: Identity | None = None, dialect: str = "fabric", grant_probe: bool = False, query_values: dict | None = None, preview_columns: tuple[str, ...] | None = None):
    if dialect not in {"fabric", "tsql", "oracle", "postgres", "sqlite", "duckdb"}:
        raise ValueError("Unsupported policy dialect")
    if not employee or not employee.strip():
        raise ValueError("A verified employee identity is required")
    try:
        trees = sqlglot.parse(sql, read=dialect)
    except sqlglot.errors.ParseError:
        raise PolicyRefusal("This SQL couldn't be read. Check the syntax and try again.") from None
    if len(trees) != 1 or not isinstance(trees[0], (exp.Select, exp.Union)):
        raise PolicyRefusal("Only a single SELECT query is supported on a connection with access rules.")
    tree = trees[0]
    if dialect == "postgres" and "%" in sql:
        tokens = sqlglot.tokenize(sql, read="postgres")
        if any("%" in token.text and token.token_type != TokenType.IDENTIFIER for token in tokens):
            raise PolicyRefusal("% (LIKE patterns and modulo) isn't supported on PostgreSQL connections with access rules yet.")
    if dialect in {"postgres", "oracle"}:
        for ident in tree.find_all(exp.Identifier):
            if not ident.quoted:
                ident.set("this", ident.name.upper() if dialect == "oracle" else ident.name.lower())
    supplied = query_values or {}
    placeholders = list(tree.find_all(exp.Placeholder))
    if {marker.name for marker in placeholders} != set(supplied):
        raise ValueError("Protected query parameter mismatch")
    _validate(tree, supplied, dialect)
    rules = {_rule_key(item.table, dialect): item for item in policy.tables}
    classified = set()
    filters = []
    for scope in traverse_scope(tree):
        for ref, source in scope.selected_sources.values():
            if isinstance(ref, exp.Table):
                classified.add(id(ref))
                if isinstance(source, Scope) and not ref.db and not ref.catalog:
                    continue
                key = f"{ref.db}.{ref.name}"
                if dialect in FLAT_DIALECTS:
                    if ref.catalog or ref.db.lower() not in ("", "main"):
                        raise PolicyRefusal("Only tables in this connection's database can be queried.")
                    key = ref.name.lower()
                if not isinstance(source, exp.Table) or key not in rules:
                    # Same wording for a table without a rule and one that doesn't exist.
                    # A name written without its schema never matches a rule, whatever it names.
                    hint = "" if ref.db or dialect in FLAT_DIALECTS else " Write table names with their schema (schema.table)."
                    raise PolicyRefusal(f"Table {ref.name} isn't available to you under this connection's access rules.{hint}")
                filters.append((ref, rules[key]))
    if not filters or classified != {id(t) for t in tree.find_all(exp.Table)}:
        raise ValueError("Unclassified company-filtered query")
    if not grant_probe and preview_columns is None:
        _refuse_hidden_columns(tree, filters, employee, identity)

    # An exempt reader's tables are read without a row filter; everything else
    # (which tables, which columns) is decided above and below as for anyone.
    # The grant probe answers "is there a grant row" and ignores exemptions:
    # callers that need to know check `row_exemption` themselves.
    exempt = not grant_probe and row_exemption(policy, identity) is not None
    values = {}
    binding_count = 0

    def bind(value):
        nonlocal binding_count
        name = f"bow_policy_{binding_count}"
        binding_count += 1
        values[name] = value
        if dialect in {"fabric", "tsql"}:
            return exp.Parameter(this=exp.Var(this=name))
        return exp.Placeholder(this=name)

    def scalar(value):
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError("Unsupported protected parameter")
        return value

    for marker in placeholders:
        value = supplied[marker.name]
        position = _param_position(marker, supplied)
        if position == "is_null":
            # Fold `:p IS NULL` to a constant: an untyped NULL bind is not
            # portable (ODBC, Oracle) and a list value has no single bind.
            # An empty list is no value, as the unprotected renderer reads it.
            empty = value is None or (isinstance(value, (list, tuple)) and not value)
            marker.parent.replace(exp.Literal.number(1).eq(exp.Literal.number(1 if empty else 0)))
        elif position == "in_list":
            items = list(value) if isinstance(value, (list, tuple)) else [] if value is None else [value]
            if len(items) > 256:
                raise ValueError("Too many protected parameter values")
            in_node = marker.parent
            in_node.set("field", None)
            # An empty list (or None) matches no row, as the unprotected path renders it.
            in_node.set("expressions", [bind(scalar(item)) for item in items] or [exp.Null()])
        else:
            marker.replace(bind(scalar(value)))

    def supported_key(value):
        # SQLite storage classes belong to values. A BLOB must never inherit
        # a text principal's grant merely because their bytes are identical.
        return exp.Anonymous(this="TYPEOF", expressions=[value.copy()]).isin(
            exp.Literal.string("text"), exp.Literal.string("integer"))

    def exact(value):
        if dialect in {"fabric", "tsql"}:
            return _exact_text(value, dialect)
        if dialect == "sqlite":
            # Byte comparison is independent of the file's column affinity and collation.
            return exp.cast(value, "BLOB", dialect="sqlite")
        if dialect == "duckdb":
            # The UTF-8 bytes of the text form: no column collation (NOCASE,
            # NOACCENT) or session default_collation applies to a BLOB.
            return exp.Anonymous(this="ENCODE", expressions=[exp.cast(value, "VARCHAR", dialect="duckdb")])
        if dialect == "postgres":
            return exp.Collate(this=exp.cast(value, "TEXT"), expression=exp.to_identifier("C", quoted=True))
        # Binary comparison is independent of Oracle session NLS settings.
        return exp.Anonymous(this="UTL_RAW.CAST_TO_RAW", expressions=[value])

    def match_values(table, key, allowed, fold=False):
        """`fold`: email addresses. Identity providers and BOW sign-in treat them
        case-insensitively, so compare lower(column) with the lowercased value.
        Every other key (company ids, project ids, group names) stays byte-exact."""
        if not allowed:
            return exp.Literal.number(1).eq(exp.Literal.number(0))
        if fold:
            allowed = list(dict.fromkeys(value.lower() for value in allowed))
        expressions = [exact(bind(value)) for value in allowed]
        column = exp.Lower(this=key.copy()) if fold else key.copy()
        matches = exact(column.copy()).isin(*expressions) if len(expressions) > 1 else exact(column).eq(expressions[0])
        if dialect == "sqlite":
            matches = exp.and_(supported_key(key), matches)
        if dialect in {"fabric", "tsql"} and not fold:
            guid_match = _native_guid_match(table, key, allowed, bind, dialect)
            if guid_match is not None:
                matches = exp.or_(matches, guid_match)
        return matches

    def physical_table(name):
        # Qualifying policy-owned names also prevents a CTE with the same name
        # from shadowing either the entitlement table or the protected base table.
        return table_expression(name, dialect)

    for ref, rule in filters:
        key = exp.column(rule.company_column, table="r", quoted=True) if rule.company_column and not exempt else None
        if key is None:
            predicate = None
        elif rule.row_values is not None:
            allowed = rule.listed_values(identity)
            if len(allowed) > 256:
                raise ValueError("Too many policy values")
            predicate = match_values(rule.table, key, allowed)
        elif rule.row_attribute:
            allowed = resolve_source(rule.row_attribute, identity) if identity else []
            if len(allowed) > 256:
                raise ValueError("Too many policy values")
            predicate = match_values(rule.table, key, allowed, fold=rule.row_attribute == "user.email")
        else:
            grants = physical_table(policy.grants_table).as_("g")
            principals = ([employee] if policy.grant_principal == "user.email" else
                          resolve_source(policy.grant_principal, identity) if identity else [])
            principals = list(dict.fromkeys(value for value in principals if value and value.strip()))
            if len(principals) > 256:
                raise ValueError("Too many grant principal values")
            principal_key = exp.column(policy.employee_column, table="g", quoted=True)
            matches = match_values(policy.grants_table, principal_key, principals,
                                   fold=policy.grant_principal == "user.email")
            if policy.source_column:
                source_key = exp.column(policy.source_column, table="g", quoted=True)
                matches = exp.and_(matches, match_values(policy.grants_table, source_key, [rule.source]))
            if not grant_probe:
                granted = exp.column(policy.company_column, table="g", quoted=True)
                same_company = exp.and_(granted.copy().eq(key.copy()), exact(granted).eq(exact(key)))
                if dialect == "sqlite":
                    same_company = exp.and_(supported_key(granted), supported_key(key), same_company)
                matches = exp.and_(matches, same_company)
            predicate = exp.Exists(this=exp.select(exp.Literal.number(1)).from_(grants).where(matches))
        if grant_probe:
            if len(filters) != 1 or not rule.uses_grant_table:
                raise ValueError("Unsupported grant probe")
            tree = exp.select(exp.Case().when(predicate, exp.Literal.number(1)).else_(exp.Literal.number(0)))
            if dialect == "oracle":
                tree = tree.from_("DUAL")
            break
        columns = rule.visible_columns(employee, identity)
        if preview_columns is not None:
            if not 1 <= len(preview_columns) <= 4 or (columns is not None and set(preview_columns).difference(columns)):
                raise ValueError("Invalid preview projection")
            columns = list(preview_columns)
        if columns == []:
            raise ValueError("No visible columns")
        projection = ["*"] if columns is None else [exp.column(c, table="r", quoted=True) for c in columns]
        rows = exp.select(*projection).from_(physical_table(rule.table).as_("r"))
        if predicate is not None:
            rows = rows.where(predicate)
        ref.replace(rows.subquery(ref.alias_or_name))
    if dialect == "postgres":
        # psycopg2 processes percent escapes even inside quoted identifiers.
        # Escape after policy matching so names and bound source values retain
        # their warehouse spelling, including in grant probes.
        for identifier in tree.find_all(exp.Identifier):
            if "%" in identifier.name:
                identifier.set("this", identifier.name.replace("%", "%%"))
    statement = tree.sql(dialect=dialect, identify=True, comments=False, unsupported_level=ErrorLevel.RAISE)
    if dialect in {"fabric", "tsql"}:
        return _odbc_bindings(statement, values, binding_count)
    return statement, values


def _viewer_projection(node):
    if isinstance(node, (exp.Column, exp.Star)):
        return True
    value = node.this if isinstance(node, exp.Alias) else node
    if not isinstance(value, (exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Count)):
        return False
    operand = value.this
    if not isinstance(operand, exp.Column) and not (isinstance(value, exp.Count) and isinstance(operand, exp.Star)):
        return False
    # Labels in shared objects must not carry literals baked into an author's code.
    aliases = {value.key, f"{value.key}_{operand.name}".lower()}
    return not isinstance(node, exp.Alias) or node.alias.lower() in aliases


def _diagnostic_print(node, frame):
    """Recognize the coder's optional debug logging. No log expression is replayed."""
    import ast
    match node:
        case ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=args, keywords=[])):
            for arg in args:
                match arg:
                    case ast.Constant():
                        continue
                    case ast.Attribute(value=ast.Name(id=name), attr="shape" | "columns") if name == frame:
                        continue
                    case ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="head"), args=[], keywords=[]) if name == frame:
                        continue
                    case ast.Call(func=ast.Name(id="list"), args=[ast.Attribute(value=ast.Name(id=name), attr="columns")], keywords=[]) if name == frame:
                        continue
                    case _:
                        return False
            return True
    return False


def saved_read(code, clients, *, connection_id=None, parameter_names=()):
    """Extract a direct protected read. No byte of the author's Python runs."""
    import ast

    message = "This report needs a live company-filtered table query"
    try:
        match ast.parse(code).body:
            case [ast.FunctionDef(name="generate_df", body=body)]:
                pass
            case _:
                raise ValueError(message)
        if len(body) >= 2 and isinstance(body[-1], ast.Return) and isinstance(body[-1].value, ast.Name):
            frame = body[-1].value.id
            body = [node for node in body if not _diagnostic_print(node, frame)]
        match body:
            case [ast.Return(value=call)]:
                pass
            case [ast.Assign(targets=[ast.Name(id=target)], value=call), ast.Return(value=ast.Name(id=returned))] if target == returned:
                pass
            case _:
                raise ValueError(message)
        match call:
            case ast.Call(func=ast.Attribute(value=ast.Subscript(value=ast.Name(id="ds_clients"),
                              slice=ast.Constant(value=key)), attr="execute_query"),
                          args=[ast.Constant(value=sql)], keywords=[]):
                pass
            case _:
                raise ValueError(message)
        if not isinstance(key, str) or not isinstance(sql, str):
            raise ValueError(message)
        if getattr(clients.get(key), "company_filtered", False) is not True:
            raise ValueError(message)
        if connection_id is not None and (not connection_id or connection_id != getattr(clients[key], "_bow_connection_id", None)):
            raise ValueError(message)
        dialect = getattr(clients[key], "policy_dialect", "fabric")
        trees = sqlglot.parse(sql, read=dialect)
        if len(trees) != 1 or not isinstance(trees[0], exp.Select):
            raise ValueError(message)
        tree = trees[0]
        # Only physical fields and aggregates over the viewer relation supply output.
        if (set(k for k, v in tree.args.items() if v) - {"expressions", "from", "where", "order", "limit", "group", "distinct"}
                or len(list(tree.find_all(exp.Select))) != 1
                or len(list(tree.find_all(exp.Table))) != 1
                or not all(_viewer_projection(col) for col in tree.expressions)):
            raise ValueError(message)
        if {marker.name for marker in tree.find_all(exp.Placeholder)} != set(parameter_names):
            raise ValueError(message)
        _validate(tree, parameter_names, dialect)
        return clients[key], sql
    except Exception:
        raise ValueError(message) from None


def shared_query_code(code, clients):
    """Rebuild approved execution without carrying Python from an earlier user."""
    client, sql = saved_read(code, clients)
    key = next(key for key, value in clients.items() if value is client)
    return f"def generate_df(ds_clients, excel_files):\n    return ds_clients[{key!r}].execute_query({sql!r})"
