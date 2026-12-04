"""Oracle stored procedures, functions and packages ride get_schemas().

Routines are opt-in (``index_routines``) and additive: they appear as schema
entries marked ``metadata_json["type"] == "routine"`` next to unchanged
tables (see app.data_sources.routines). These tests pin how the Oracle
dictionary is read into that shape, against a fake driver that serves each
ALL_* view separately and refuses joins (a join of dictionary views is the
shape that hangs on 10g/11g; see test_oracledb_schema_discovery).

What the assertions defend:

* off by default: no routine statement runs unless the connection opts in
* standalone procedures / functions: kind, IN / OUT / IN OUT parameters,
  return type, source with a CREATE OR REPLACE header
* a PACKAGE is one entry, with a signature per public subprogram (overloads
  and no-argument members included) and spec + body as its source
* source Oracle will not show (wrapped, body hidden from an EXECUTE grantee,
  none at all) is flagged, not dropped and not shown as empty
* the owner filter scopes routines exactly like tables
* a failing routine read costs nothing but the routines
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

import app.data_sources.clients.oracledb_client as oc
import app.data_sources.routines as oc_routines
from app.data_sources.routines import is_routine, routine_kind, routine_meta

# ---------------------------------------------------------------------------
# Fake Oracle dictionary
# ---------------------------------------------------------------------------

TABLES = {
    "SALES": {"ORDERS": [("ID", "NUMBER"), ("STATUS", "VARCHAR2")]},
    "OTHER": {"T": [("X", "NUMBER")]},
}

# (owner, name, type)
OBJECTS = [
    ("SALES", "CLOSE_MONTH", "PROCEDURE"),
    ("SALES", "NET_AMOUNT", "FUNCTION"),
    ("SALES", "BILLING", "PACKAGE"),
    ("SALES", "BILLING", "PACKAGE BODY"),
    ("SALES", "SECRET_PKG", "PACKAGE"),
    ("SALES", "SECRET_PKG", "PACKAGE BODY"),
    ("SALES", "OPAQUE", "PROCEDURE"),
    # Readable, though "wrapped" is in its name, a parameter and a comment.
    ("SALES", "WRAPPED_ORDERS", "PROCEDURE"),
    # Declares a constant only: no body, nothing to call.
    ("SALES", "CONSTS", "PACKAGE"),
    # Eleven overloads of one member.
    ("SALES", "MANY", "PACKAGE"),
    ("SALES", "MANY", "PACKAGE BODY"),
    ("OTHER", "HIDDEN_PROC", "PROCEDURE"),
    # No body listed, owned by another account than the login.
    ("OTHER", "SPEC_ONLY", "PACKAGE"),
]

# (owner, package, procedure_name) — ALL_PROCEDURES rows for package members
PACKAGE_MEMBERS = [
    ("SALES", "BILLING", "INVOICE"),
    ("SALES", "BILLING", "REFRESH_ALL"),
    ("SALES", "BILLING", "TOTAL"),
    ("SALES", "SECRET_PKG", "RUN"),
    ("SALES", "MANY", "FN"),
    ("OTHER", "SPEC_ONLY", "PING"),
]

# (owner, package, object, overload, arg, position, data_type, in_out, type_owner, type_name, type_subname)
ARGUMENTS = [
    ("SALES", None, "CLOSE_MONTH", None, "P_MONTH", 1, "DATE", "IN", None, None, None),
    ("SALES", None, "CLOSE_MONTH", None, "P_ROWS", 2, "NUMBER", "OUT", None, None, None),
    ("SALES", None, "CLOSE_MONTH", None, "P_LOG", 3, "VARCHAR2", "IN/OUT", None, None, None),
    ("SALES", None, "NET_AMOUNT", None, None, 0, "NUMBER", "OUT", None, None, None),
    ("SALES", None, "NET_AMOUNT", None, "P_AMOUNT", 1, "NUMBER", "IN", None, None, None),
    # INVOICE is overloaded; TOTAL is a function returning a package record type.
    ("SALES", "BILLING", "INVOICE", "1", "P_ORDER_ID", 1, "NUMBER", "IN", None, None, None),
    ("SALES", "BILLING", "INVOICE", "2", "P_CUSTOMER", 1, "VARCHAR2", "IN", None, None, None),
    ("SALES", "BILLING", "TOTAL", None, None, 0, "PL/SQL RECORD", "OUT", "SALES", "BILLING", "T_TOTAL"),
    ("SALES", "BILLING", "TOTAL", None, "P_YEAR", 1, "NUMBER", "IN", None, None, None),
    # REFRESH_ALL takes no arguments: only the placeholder row some versions emit.
    ("SALES", "BILLING", "REFRESH_ALL", None, None, 1, None, "IN", None, None, None),
    ("SALES", "SECRET_PKG", "RUN", None, None, 1, None, "IN", None, None, None),
    ("OTHER", None, "HIDDEN_PROC", None, "P", 1, "NUMBER", "IN", None, None, None),
    ("SALES", None, "WRAPPED_ORDERS", None, "WRAPPED", 1, "NUMBER", "IN", None, None, None),
    *[("SALES", "MANY", "FN", str(n), f"P_{n}", 1, "NUMBER", "IN", None, None, None) for n in range(1, 12)],
    ("OTHER", "SPEC_ONLY", "PING", None, None, 1, None, "IN", None, None, None),
]

# (owner, name, type) -> lines
SOURCE = {
    ("SALES", "CLOSE_MONTH", "PROCEDURE"): [
        "PROCEDURE close_month(p_month DATE, p_rows OUT NUMBER, p_log IN OUT VARCHAR2) AS\n",
        "BEGIN\n",
        "  SELECT COUNT(*) INTO p_rows FROM orders WHERE status = 'COMPLETE';\n",
        "END;\n",
    ],
    ("SALES", "NET_AMOUNT", "FUNCTION"): [
        "FUNCTION net_amount(p_amount NUMBER) RETURN NUMBER AS\n",
        "BEGIN RETURN p_amount * 0.83; END;\n",
    ],
    ("SALES", "BILLING", "PACKAGE"): [
        "PACKAGE billing AS\n",
        "  PROCEDURE invoice(p_order_id NUMBER);\n",
        "END billing;\n",
    ],
    ("SALES", "BILLING", "PACKAGE BODY"): [
        "PACKAGE BODY billing AS\n",
        "  PROCEDURE invoice(p_order_id NUMBER) IS BEGIN NULL; END; -- VAT 17%\n",
        "END billing;\n",
    ],
    ("SALES", "SECRET_PKG", "PACKAGE"): ["PACKAGE secret_pkg AS\n", "  PROCEDURE run;\n", "END;\n"],
    ("SALES", "SECRET_PKG", "PACKAGE BODY"): ["PACKAGE BODY secret_pkg wrapped \n", "a000000\n", "b2\n"],
    # OPAQUE: wrapped standalone procedure.
    ("SALES", "OPAQUE", "PROCEDURE"): ["PROCEDURE opaque wrapped \n", "a000000\n"],
    ("OTHER", "HIDDEN_PROC", "PROCEDURE"): ["PROCEDURE hidden_proc(p NUMBER) AS BEGIN NULL; END;\n"],
    ("SALES", "WRAPPED_ORDERS", "PROCEDURE"): [
        "PROCEDURE wrapped_orders(wrapped NUMBER) AS -- wrapped\n",
        "BEGIN NULL; END;\n",
    ],
    ("SALES", "CONSTS", "PACKAGE"): ["PACKAGE consts AS\n", "  c_vat CONSTANT NUMBER := 0.17;\n", "END;\n"],
    ("SALES", "MANY", "PACKAGE"): ["PACKAGE many AS\n", "  -- eleven overloads of fn\n", "END;\n"],
    ("SALES", "MANY", "PACKAGE BODY"): ["PACKAGE BODY many AS\n", "END;\n"],
    ("OTHER", "SPEC_ONLY", "PACKAGE"): ["PACKAGE spec_only AS\n", "  PROCEDURE ping;\n", "END;\n"],
}


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def scalar(self):
        return self._rows[0][0] if self._rows else None


class FakeOracle:
    VIEWS = ("all_col_comments", "all_tab_comments", "all_tab_columns", "all_tables", "all_views",
             "all_objects", "all_procedures", "all_arguments", "all_source")

    def __init__(self, hide_bodies=False, fail_on=None):
        self.statements = []
        self.hide_bodies = hide_bodies
        self.fail_on = fail_on

    def execute(self, clause, params=None):
        sql = str(clause).lower()
        self.statements.append(sql)
        if sql.strip().startswith("alter session"):
            return _Result([])
        views = [v for v in self.VIEWS if v in sql]
        if len(views) != 1:
            raise AssertionError(f"dictionary views joined (hangs on 10g): {sql[:120]}")
        view = views[0]
        if view == self.fail_on:
            raise RuntimeError("ORA-00942: table or view does not exist")
        owners = set((params or {}).values())
        if view in ("all_col_comments", "all_tab_comments"):
            return _Result([])
        if view == "all_tab_columns":
            return _Result([(o, t, c, dt) for o in sorted(owners) for t, cols in TABLES.get(o, {}).items()
                            for c, dt in cols])
        if view == "all_objects":
            # Oracle lists a PACKAGE BODY only to an account allowed to read it.
            return _Result([r for r in OBJECTS if r[0] in owners
                            and not (self.hide_bodies and r[2] == "PACKAGE BODY")])
        if view == "all_procedures":
            return _Result([r for r in PACKAGE_MEMBERS if r[0] in owners])
        if view == "all_arguments":
            return _Result([r for r in ARGUMENTS if r[0] in owners])
        if view == "all_source":
            rows = []
            for (o, n, t), lines in SOURCE.items():
                if o not in owners or (self.hide_bodies and t == "PACKAGE BODY"):
                    continue
                rows += [(o, n, t, line) for line in lines]
            return _Result(rows)
        raise AssertionError(f"unexpected statement: {sql[:120]}")


def _install(monkeypatch, conn):
    @contextmanager
    def _connect(self):
        yield conn

    monkeypatch.setattr(oc.OracledbClient, "connect", _connect)
    monkeypatch.setattr(oc, "attach_foreign_keys", lambda *a, **k: 0)
    return conn


@pytest.fixture()
def fake(monkeypatch):
    return _install(monkeypatch, FakeOracle())


def _client(**overrides):
    params = {"host": "dbhost", "port": 1521, "service_name": "dwh", "user": "sales", "password": "x",
              "index_routines": True}
    params.update(overrides)
    return oc.OracledbClient(**params)


def _routines(entries):
    return {t.name: t for t in entries if is_routine(t)}


# ---------------------------------------------------------------------------


def test_off_by_default_runs_no_routine_statement(fake):
    entries = _client(index_routines=False).get_schemas()
    assert {t.name for t in entries} == {"SALES.ORDERS"}
    assert not any(v in sql for sql in fake.statements
                   for v in ("all_objects", "all_procedures", "all_arguments", "all_source"))


def test_routines_are_added_next_to_unchanged_tables(fake):
    entries = _client().get_schemas()
    names = [t.name for t in entries]
    assert len(names) == len(set(names))
    assert {t.name for t in entries if not is_routine(t)} == {"SALES.ORDERS"}
    assert set(_routines(entries)) == {
        "SALES.CLOSE_MONTH", "SALES.NET_AMOUNT", "SALES.BILLING", "SALES.SECRET_PKG", "SALES.OPAQUE",
        "SALES.WRAPPED_ORDERS", "SALES.CONSTS", "SALES.MANY",
    }


def test_standalone_procedure_parameters_modes_and_source(fake):
    proc = _routines(_client().get_schemas())["SALES.CLOSE_MONTH"]
    assert routine_kind(proc) == "procedure"
    assert proc.metadata_json["schema"] == "SALES"
    modes = {c.name: (c.metadata or {}).get("mode") for c in proc.columns}
    assert modes == {"P_MONTH": "IN", "P_ROWS": "OUT", "P_LOG": "IN OUT"}
    meta = routine_meta(proc)
    assert meta["language"] == "PL/SQL"
    assert meta["signatures"] == [
        "procedure SALES.CLOSE_MONTH(P_MONTH DATE, OUT P_ROWS NUMBER, IN OUT P_LOG VARCHAR2)"
    ]
    assert meta["definition"].startswith("CREATE OR REPLACE PROCEDURE close_month(")
    assert "status = 'COMPLETE'" in meta["definition"]


def test_standalone_function_return_type_is_not_a_parameter(fake):
    fn = _routines(_client().get_schemas())["SALES.NET_AMOUNT"]
    assert routine_kind(fn) == "function"
    assert routine_meta(fn)["returns"] == "NUMBER"
    assert [c.name for c in fn.columns] == ["P_AMOUNT"]
    assert routine_meta(fn)["signatures"] == ["function SALES.NET_AMOUNT(P_AMOUNT NUMBER) returns NUMBER"]


def test_package_is_one_entry_with_a_signature_per_subprogram(fake):
    pkg = _routines(_client().get_schemas())["SALES.BILLING"]
    meta = routine_meta(pkg)
    assert routine_kind(pkg) == "procedure"  # mixed members
    assert sorted(meta["signatures"]) == sorted([
        "procedure SALES.BILLING.INVOICE(P_ORDER_ID NUMBER)",
        "procedure SALES.BILLING.INVOICE(P_CUSTOMER VARCHAR2)",
        "procedure SALES.BILLING.REFRESH_ALL()",
        "function SALES.BILLING.TOTAL(P_YEAR NUMBER) returns SALES.BILLING.T_TOTAL",
    ])
    assert meta["overloads"] == 4
    # Members are different subprograms: no entry-level return type, and
    # parameters keyed by member so unrelated ones never merge.
    assert "returns" not in meta
    assert [c.name for c in pkg.columns] == ["INVOICE.P_ORDER_ID", "INVOICE.P_CUSTOMER", "TOTAL.P_YEAR"]
    # Spec, then body, each once.
    definition = meta["definition"]
    assert definition.index("CREATE OR REPLACE PACKAGE billing") < definition.index(
        "CREATE OR REPLACE PACKAGE BODY billing")
    assert definition.count("VAT 17%") == 1


def test_hidden_package_body_keeps_the_spec_and_says_so(monkeypatch):
    _install(monkeypatch, FakeOracle(hide_bodies=True))
    # Only another account than the owner can be refused the body.
    pkg = _routines(_client(user="limited", schema="sales").get_schemas())["SALES.BILLING"]
    meta = routine_meta(pkg)
    assert meta["definition_available"] is True
    assert "PROCEDURE invoice(p_order_id NUMBER);" in meta["definition"]
    assert "VAT 17%" not in meta["definition"]
    # The body object is not listed either, so it cannot be told from "no body".
    assert "body, if any, is not visible" in meta["definition"]


def test_listed_but_unreadable_body_says_so(monkeypatch):
    conn = FakeOracle()
    _install(monkeypatch, conn)
    del SOURCE[("SALES", "BILLING", "PACKAGE BODY")]
    try:
        meta = routine_meta(_routines(_client().get_schemas())["SALES.BILLING"])
    finally:
        SOURCE[("SALES", "BILLING", "PACKAGE BODY")] = [
            "PACKAGE BODY billing AS\n",
            "  PROCEDURE invoice(p_order_id NUMBER) IS BEGIN NULL; END; -- VAT 17%\n",
            "END billing;\n",
        ]
    assert meta["definition"].endswith("-- Package body not readable by this account.")


def test_wrapped_source_is_flagged_not_shown(fake):
    routines = _routines(_client().get_schemas())
    opaque = routine_meta(routines["SALES.OPAQUE"])
    assert opaque["definition_available"] is False
    assert opaque["unavailable_reason"] == "wrapped"
    assert "definition" not in opaque
    secret = routine_meta(routines["SALES.SECRET_PKG"])
    assert "a000000" not in secret["definition"]
    assert "body is wrapped" in secret["definition"]


def test_wrapped_in_a_name_parameter_or_comment_is_still_readable(fake):
    meta = routine_meta(_routines(_client().get_schemas())["SALES.WRAPPED_ORDERS"])
    assert meta["definition_available"] is True
    assert "unavailable_reason" not in meta
    assert meta["definition"].startswith("CREATE OR REPLACE PROCEDURE wrapped_orders(wrapped NUMBER)")


def test_declarations_only_package_offers_nothing_to_call(fake):
    consts = _routines(_client().get_schemas())["SALES.CONSTS"]
    meta = routine_meta(consts)
    assert routine_kind(consts) == "package"
    assert meta["signatures"] == []
    assert "c_vat CONSTANT NUMBER" in meta["definition"]
    # Owned by the login and no body listed: a spec-only package, no note.
    assert "body" not in meta["definition"].lower()


def test_unlisted_body_of_another_owner_is_not_claimed_absent(fake):
    meta = routine_meta(_routines(_client(schema="sales,other").get_schemas())["OTHER.SPEC_ONLY"])
    assert meta["definition"].endswith("-- Package body, if any, is not visible to this account.")


def test_overloads_sort_numerically(fake):
    sigs = routine_meta(_routines(_client().get_schemas())["SALES.MANY"])["signatures"]
    assert sigs == [f"procedure SALES.MANY.FN(P_{n} NUMBER)" for n in range(1, 12)]


def test_line_cap_marks_the_source_truncated(fake, monkeypatch):
    import app.data_sources.routines as routines_mod

    monkeypatch.setattr(routines_mod, "ORACLE_MAX_SOURCE_LINES", 2)
    routines = _routines(_client().get_schemas())
    proc = routine_meta(routines["SALES.CLOSE_MONTH"])  # 4 source lines
    assert proc["definition_truncated"] is True
    assert "status = 'COMPLETE'" not in proc["definition"]
    fn = routine_meta(routines["SALES.NET_AMOUNT"])  # exactly 2 lines: complete
    assert "definition_truncated" not in fn


def test_wrapped_source_gets_an_oracle_fitting_message():
    from app.ai.context.sections.tables_schema_section import _render_routine_xml

    entry = next(t for t in oc.build_routine_tables(
        [oc_routines.RoutineVariant(schema="SALES", name="OPAQUE", kind="procedure",
                                    definition_available=False, unavailable_reason="wrapped")],
        (), lambda s, n: f"{s}.{n}"))
    xml = _render_routine_xml(entry, include_definition=True)
    assert "wrapped" in xml and "VIEW DEFINITION" not in xml


def test_configured_schemas_scope_routines_like_tables(fake):
    entries = _client(user="someone_else", schema="sales,other").get_schemas()
    routines = _routines(entries)
    assert "OTHER.HIDDEN_PROC" in routines and "SALES.CLOSE_MONTH" in routines
    entries = _client(user="someone_else", schema="sales").get_schemas()
    assert not any(n.startswith("OTHER.") for n in _routines(entries))


def test_routine_reads_never_join_dictionary_views(fake):
    _client().get_schemas()
    for sql in fake.statements:
        assert sum(v in sql for v in FakeOracle.VIEWS) <= 1


def test_failed_routine_read_keeps_the_tables(monkeypatch):
    _install(monkeypatch, FakeOracle(fail_on="all_arguments"))
    client = _client()
    entries = client.get_schemas()
    assert [t.name for t in entries] == ["SALES.ORDERS"]
    assert client.unindexed_entry_types() == ["routine"]


def test_config_exposes_the_opt_in_switch_off_by_default():
    from app.schemas.data_sources.configs import OracleConfig

    cfg = OracleConfig(host="h", service_name="s")
    assert cfg.index_routines is False
    assert OracleConfig(host="h", service_name="s", index_routines=True).index_routines is True


def test_read_only_guard_refuses_running_a_procedure():
    from app.ai.code_execution.sql_guard import ReadOnlyViolation, ensure_read_only

    for sql in ("BEGIN sales.close_month(SYSDATE); END;",
                "CALL sales.close_month(SYSDATE)",
                "EXEC sales.close_month(SYSDATE)"):
        with pytest.raises(ReadOnlyViolation):
            # The client the agent's queries actually reach.
            ensure_read_only(object.__new__(oc.OracledbClient), sql)
