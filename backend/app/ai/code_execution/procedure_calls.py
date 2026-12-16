"""Stored procedures the agent may run (SQL Server).

Procedures are opaque to the read-only guard: it cannot see what one does.
So no procedure runs unless an admin opted the connection in
(``run_procedures``, shown once routine indexing is on) and the procedure is
an indexed one that the agent has enabled, like a table. Everything else that
looks like a procedure call stays refused, as before.

One statement shape is accepted, read by a full-text grammar rather than a
blocklist, so anything outside it is refused:

    EXEC[UTE] schema.procedure [arg [, arg] ...] [;]
    arg := [@name =] number | 'text' | N'text' | NULL | DEFAULT

No variables (``EXEC @p``, ``@x = @y``), no OUTPUT, no WITH clause, no
comments, no second statement (T-SQL needs no separator, so anything after
the last argument is refused), no three-part names, no system procedures.
A string argument is data: what a procedure does with it is the procedure's
own code, which the admin approved by enabling it.

Used by the code scan (``code_execution``), the read-only guard
(``sql_guard``), table scope (``table_scope``) and the SQL Server client,
which re-checks before it sends.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# The client attribute holding the procedures this agent may run, as
# (schema, name) pairs lowered; set by DataSourceService._attach_table_scope.
RUNNABLE_PROCEDURES_ATTR = "_bow_runnable_procedures"

_WS = r"[ \t\r\n]"
# A regular identifier (ASCII; a name with other characters needs brackets)
# or a bracketed one without "]" inside. Not '#' (temporary procedure) or
# '@' (a variable holding the name).
_PART = r"(?:[A-Za-z_][A-Za-z0-9_@$#]*|\[[^\]\r\n]{1,128}\])"
_NAME = rf"(?P<name>{_PART}(?:\.{_PART})*)"
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_TEXT = r"[Nn]?'(?:[^']|'')*'"
_VALUE = rf"(?:{_NUMBER}|{_TEXT}|NULL|DEFAULT)"
_ARG = rf"(?:@[A-Za-z_][A-Za-z0-9_@$#]*{_WS}*={_WS}*)?{_VALUE}"
_CALL = re.compile(
    rf"{_WS}*EXEC(?:UTE)?{_WS}+{_NAME}(?:{_WS}+{_ARG}(?:{_WS}*,{_WS}*{_ARG})*)?{_WS}*;?{_WS}*",
    re.IGNORECASE,
)
# Text that starts like a procedure call, accepted or not: for a refusal
# that names the accepted shape.
_LOOKS_LIKE_CALL = re.compile(rf"^{_WS}*EXEC(?:UTE)?\b", re.IGNORECASE)

ACCEPTED_SHAPE = ("EXEC schema.procedure @param = <number | 'text' | NULL>, ... as the whole statement: "
                  "no variables, OUTPUT, comments or other statements")

_SYSTEM_SCHEMAS = frozenset({"sys", "information_schema"})
_SYSTEM_PREFIXES = ("sp_", "xp_", "dt_")


class ProcedureCallRefused(ValueError):
    """A procedure call that may not run here; the text says why and what
    to do instead."""


@dataclass(frozen=True)
class ProcedureCall:
    schema: str
    name: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.schema.lower(), self.name.lower())

    @property
    def shown(self) -> str:
        return f"{self.schema}.{self.name}"


def _unbracket(part: str) -> str:
    return part[1:-1] if part.startswith("[") else part


def _split_name(name: str) -> list[str]:
    parts, buf, in_bracket = [], "", False
    for ch in name:
        if ch == "[":
            in_bracket = True
        elif ch == "]":
            in_bracket = False
        if ch == "." and not in_bracket:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    parts.append(buf)
    return [_unbracket(p) for p in parts]


def parse_procedure_call(sql: Any) -> list[str] | None:
    """The name parts of `sql` when the whole text is one call of the accepted
    shape, else None. Says nothing about whether it may run."""
    if type(sql) is not str:
        return None
    m = _CALL.fullmatch(sql)
    if not m:
        return None
    return _split_name(m.group("name"))


def looks_like_procedure_call(sql: Any) -> bool:
    return type(sql) is str and bool(_LOOKS_LIKE_CALL.match(sql))


def offers_procedures(client: Any) -> bool:
    """Whether `client` is a connection an admin can let run procedures."""
    return hasattr(type(client), "run_procedures") or "run_procedures" in getattr(client, "__dict__", {})


def runnable_procedures(client: Any) -> frozenset[tuple[str, str]]:
    value = getattr(client, RUNNABLE_PROCEDURES_ATTR, None)
    return value if isinstance(value, frozenset) else frozenset()


def check_procedure_call(client: Any, sql: Any) -> ProcedureCall | None:
    """The procedure `sql` calls when it may run on `client`; None when `sql`
    is not a procedure call at all (the other checks decide). Raises
    ProcedureCallRefused for a call that may not run."""
    parts = parse_procedure_call(sql)
    if parts is None:
        if looks_like_procedure_call(sql) and getattr(client, "run_procedures", False) is True:
            raise ProcedureCallRefused(
                f"This procedure call is not in the accepted form. Write it as {ACCEPTED_SHAPE}."
            )
        return None
    if getattr(client, "run_procedures", False) is not True:
        if offers_procedures(client):
            raise ProcedureCallRefused(
                "Stored procedures do not run on this connection: an admin can turn on "
                "'Allow the agent to run indexed procedures' in its settings. Meanwhile read the "
                "procedure's source with describe_tables and write its logic as a SELECT."
            )
        return None
    if getattr(client, "company_filtered", False) is True:
        raise ProcedureCallRefused(
            "Stored procedures do not run on a connection with access rules: the rules cannot "
            "be applied inside a procedure. Write the procedure's logic as a SELECT."
        )
    if len(parts) != 2:
        raise ProcedureCallRefused(
            "Name the procedure as schema.procedure (for example dbo.my_procedure), exactly as "
            "listed in the schema; a database or server prefix is not accepted."
        )
    call = ProcedureCall(schema=parts[0], name=parts[1])
    if call.schema.lower() in _SYSTEM_SCHEMAS or call.name.lower().startswith(_SYSTEM_PREFIXES):
        raise ProcedureCallRefused(f"{call.shown} is a system procedure; system procedures never run.")
    if call.key not in runnable_procedures(client):
        raise ProcedureCallRefused(
            f"{call.shown} is not an indexed procedure enabled for this agent, so it cannot run. "
            "Only the procedures listed in the schema as runnable can be called."
        )
    return call


def allows_procedure_calls(client: Any) -> bool:
    """Whether code calling `client` may hold procedure-call text (the code
    scan then leaves the decision to the guard, which sees the final text)."""
    return getattr(client, "run_procedures", False) is True
