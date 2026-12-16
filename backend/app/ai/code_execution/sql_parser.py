"""Shared SQL parsing for the read-only and table-access guards.

sqlglot 27's SQLite parser inherits the standard SQL IS predicate parser,
which accepts literals but not SQLite's general right-hand expressions.
Keep this compatibility extension local to guard parsing; never rewrite the
query sent to the source or mutate sqlglot's global SQLite dialect.

sqlglot 27's T-SQL parser reads two table-hint forms SQL Server accepts
differently from the engine: `t (NOLOCK)`, the legacy form without WITH, as
a call of a function named t, and `t WITH (NOLOCK) alias`, the hint before
the alias, not at all. The guard dialects below read both as the table with
its hint, so its name is checked like any other.
"""

import sqlglot
from sqlglot import exp
from sqlglot.dialects.fabric import Fabric
from sqlglot.dialects.sqlite import SQLite
from sqlglot.dialects.tsql import TSQL
from sqlglot.tokens import TokenType


class _SQLiteGuardDialect(SQLite):
    class Parser(SQLite.Parser):
        def _parse_is(self, this):
            # SQLite permits any expression on the RHS of IS [NOT], including
            # columns, functions and subqueries. Parse them into the tree so
            # both guards can inspect nested reads/writes as usual.
            # https://www.sqlite.org/lang_expr.html#operators_and_parse_affecting_attributes
            negate = self._match(TokenType.NOT)
            if self._match_text_seq("DISTINCT", "FROM"):
                kind = exp.NullSafeEQ if negate else exp.NullSafeNEQ
                return self.expression(kind, this=this, expression=self._parse_bitwise())

            predicate = self.expression(exp.Is, this=this, expression=self._parse_bitwise())
            return self.expression(exp.Not, this=predicate) if negate else predicate


# The table hints SQL Server accepts without WITH, as in `t (NOLOCK)`:
# https://learn.microsoft.com/en-us/sql/t-sql/queries/hints-transact-sql-table
_HINTS_WITHOUT_WITH = frozenset({
    "NOLOCK", "READUNCOMMITTED", "UPDLOCK", "REPEATABLEREAD", "SERIALIZABLE", "READCOMMITTED",
    "TABLOCK", "TABLOCKX", "PAGLOCK", "ROWLOCK", "NOWAIT", "READPAST", "XLOCK", "SNAPSHOT", "NOEXPAND",
})


def _legacy_hints(call: exp.Anonymous) -> list[str] | None:
    """The hints of `name (NOLOCK, ...)` when every argument is a bare hint
    keyword, else None (a real call, left as one)."""
    names = []
    for arg in call.expressions:
        ident = arg.this if isinstance(arg, exp.Column) else None
        if (not isinstance(ident, exp.Identifier) or ident.quoted or len(arg.parts) != 1
                or ident.name.upper() not in _HINTS_WITHOUT_WITH):
            return None
        names.append(ident.name.upper())
    return names or None


class _TSQLGuardParser(TSQL.Parser):
    # Hints written before the alias (`t WITH (NOLOCK) x`), held from
    # _parse_version until _parse_table_hints places them on the table.
    _early_hints = None

    def _parse_version(self):
        # Called between a table's name and its alias.
        if self._match_pair(TokenType.WITH, TokenType.L_PAREN, advance=False):
            index = self._index
            hints = super()._parse_table_hints()
            if self._curr is not None and self._curr.text.upper() in ("PIVOT", "UNPIVOT"):
                # `t WITH (NOLOCK) PIVOT (...)`: no alias follows, and the
                # alias parser would take PIVOT for one. Left to sqlglot,
                # which reads these hints after the (absent) alias.
                self._retreat(index)
            else:
                self._early_hints = hints
        return super()._parse_version()

    def _parse_table_hints(self):
        hints = list(self._early_hints or [])
        self._early_hints = None
        hints.extend(super()._parse_table_hints() or [])
        return hints or None

    def _parse_table(self, *args, **kwargs):
        # A table parsed inside another one's version clause or hints must
        # not take or clear the outer table's pending hints.
        outer, self._early_hints = self._early_hints, None
        try:
            table = super()._parse_table(*args, **kwargs)
            if self._early_hints:
                # Hints read but never placed in the tree (an `AT` index
                # form): refused, so nothing in them escapes the checks.
                self.raise_error("Expected an alias after the table hints")
        finally:
            self._early_hints = outer
        call = table.this if isinstance(table, exp.Table) else None
        legacy = _legacy_hints(call) if isinstance(call, exp.Anonymous) else None
        if legacy:
            # `dwh.t (NOLOCK)`: the table dwh.t with a hint, not a call. A
            # function and a table cannot share a name in one schema, so the
            # engine reads it the same way whenever the name is a table.
            name = call.this
            table.set("this", name.copy() if isinstance(name, exp.Identifier)
                      else exp.Identifier(this=str(name), quoted=False))
            table.set("hints", [exp.WithTableHint(expressions=[exp.var(h) for h in legacy]),
                                *(table.args.get("hints") or [])])
        return table


class _TSQLGuardDialect(TSQL):
    class Parser(_TSQLGuardParser):
        pass


class _FabricGuardDialect(Fabric):
    class Parser(_TSQLGuardParser, Fabric.Parser):
        pass


_GUARD_DIALECTS = {"tsql": _TSQLGuardDialect, "fabric": _FabricGuardDialect}


def parse_guard_sql(sql: str, dialect: str) -> list[exp.Expression | None]:
    """Parse the original SQL, preserving every node for security inspection."""
    if dialect == "sqlite":
        return _SQLiteGuardDialect().parse(sql)
    if dialect in _GUARD_DIALECTS:
        return _GUARD_DIALECTS[dialect]().parse(sql)
    return sqlglot.parse(sql, read=dialect)


def tokenize_guard_sql(sql: str, dialect: str) -> list:
    """The tokens `parse_guard_sql` parses `sql` from: a node's `start` in
    its meta is the `start` of one of them."""
    if dialect == "sqlite":
        return _SQLiteGuardDialect().tokenize(sql)
    return sqlglot.Dialect.get_or_raise(dialect or None).tokenize(sql)
