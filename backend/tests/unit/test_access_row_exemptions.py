"""Row-filter exceptions on connection access rules.

An exception names a user, group or role (by id) that reads every row of
every row-filtered table. The contract, checked on the real readers (SQLite,
DuckDB and QVD through its DuckDB cache) rather than on compiled SQL text:

- an exempt reader gets every row, whichever rule kind filters the table
  (grant table or a person's property);
- everything else still applies to them: column limits, tables without a rule,
  the grant table, the single-SELECT surface;
- matching is by id only: a group *named* like an exempt id, an anonymous
  identity, or an id nobody holds grants nothing;
- the "you have no access" explanation never fires for an exempt reader.

The fixtures in tests/config/live_access hold six sales rows across ACME,
acme, GLOBEX and INITECH; only Bob has a sales grant (GLOBEX) besides Alice.
"""

import asyncio
import shutil
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.data_sources.clients.duckdb_client import DuckDBClient
from app.data_sources.clients.sqlite_client import SqliteClient
from app.data_sources.fabric_company_rls import CompanyPolicy, PolicyRefusal, row_exemption
from app.data_sources.fast.rls import Identity
from app.data_sources.query_tag import query_tag_scope

FIXTURES = Path(__file__).resolve().parents[1] / "config" / "live_access"
_QVD_BIN = Path(__file__).resolve().parents[3] / "tools" / "qvd2parquet" / "target" / "release" / "qvd2parquet"

AUDITORS = "6f1c1a52-0b8e-4c55-9d7e-1b2a3c4d5e6f"
FINANCE = "a0b1c2d3-e4f5-4a6b-8c9d-0e1f2a3b4c5d"
DANA = "11111111-2222-4333-8444-555555555555"

BASE = dict(
    grants_table="grants", employee_column="employee", company_column="company", source_column="resource",
    tables=[
        dict(table="sales", company_column="company", source="sales",
             columns={"order_id": None, "company": None, "region": None, "amount": None,
                      "margin": ["alice@example.com"]}),
        # The same table family filtered by a person's own property instead.
        dict(table="targets", company_column="company", row_attribute="custom.companies"),
    ],
)
POLICY = CompanyPolicy.model_validate(dict(BASE, row_exemptions=[
    dict(principal_type="user", principal_id=DANA),
    dict(principal_type="group", principal_id=AUDITORS),
    dict(principal_type="role", principal_id=FINANCE),
]))

ALL_SALES = 6
ALL_TARGETS = 3


def _people():
    """Readers and whether an exception should match them."""
    return {
        "bob": (Identity(user_id="u-bob", email="bob@example.com"), False),
        "dana (user)": (Identity(user_id=DANA, email="dana@example.com"), True),
        "erin (group)": (Identity(user_id="u-erin", email="erin@example.com",
                                  group_ids={AUDITORS, "other"}, group_names={"Auditors"}), True),
        "frank (role)": (Identity(user_id="u-frank", email="frank@example.com",
                                  role_ids={FINANCE}, role_names={"Finance"}), True),
        # Names never match: a group called like the exempt id is not that group.
        "mallory (name)": (Identity(user_id="u-mallory", email="mallory@example.com",
                                    group_names={AUDITORS}, role_names={FINANCE}), False),
        # An identity with no member behind it never matches, whatever ids it carries.
        "anonymous": (Identity(user_id=None, email="anon@example.com", group_ids={AUDITORS}), False),
    }


def _bound(make, identity):
    client = make()
    client.bind_company_reader(POLICY, identity.email, identity)
    return client


def _check(make):
    make().validate_company_policy(POLICY)
    for who, (identity, exempt) in _people().items():
        assert (row_exemption(POLICY, identity) is not None) is exempt, who
        reader = _bound(make, identity)
        sales = reader.execute_query("SELECT order_id, company FROM sales")
        targets = reader.execute_query("SELECT company FROM targets")
        if exempt:
            assert len(sales) == ALL_SALES, who
            assert len(targets) == ALL_TARGETS, who
            # Aggregates and joins see the unfiltered rows too.
            total = reader.execute_query("SELECT COUNT(*) AS n FROM sales s JOIN targets t ON s.company = t.company")
            assert total.iloc[0, 0] == 5, who
        else:
            assert len(sales) <= 2, who        # Bob's GLOBEX grant, or nothing
            assert targets.empty, who          # nobody here has custom.companies set
        # Rows only: the margin column, the grant table and unruled tables stay closed.
        assert "margin" not in reader.execute_query("SELECT * FROM sales").columns, who
        with pytest.raises(PolicyRefusal):
            reader.execute_query("SELECT margin FROM sales")
        for sql in ("SELECT * FROM grants", "SELECT * FROM payroll"):
            with pytest.raises(ValueError):
                reader.execute_query(sql)

    # The no-access explanation is about missing grants; an exempt reader has none
    # and still gets rows, not a refusal.
    with query_tag_scope(source="agent"):
        dana = _bound(make, _people()["dana (user)"][0])
        assert len(dana.execute_query("SELECT * FROM targets")) == ALL_TARGETS
        carol = _bound(make, Identity(user_id="u-carol", email="carol@example.com"))
        with pytest.raises(PolicyRefusal):
            carol.execute_query("SELECT * FROM sales")


def test_sqlite_exceptions_see_every_row_and_nothing_more(tmp_path):
    path = tmp_path / "warehouse.sqlite"
    with sqlite3.connect(path) as db:
        for name in ("sales", "grants", "targets", "payroll"):
            lines = (FIXTURES / f"{name}.csv").read_text().splitlines()
            header = lines[0].split(",")
            numeric = {"order_id", "amount", "margin", "quota", "salary"}
            db.execute(f"CREATE TABLE {name} ({', '.join(c + (' INTEGER' if c in numeric else ' TEXT') for c in header)})")
            db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(header))})",
                           [row.split(",") for row in lines[1:]])
    _check(lambda: SqliteClient(str(path)))


def test_duckdb_exceptions_see_every_row_and_nothing_more(tmp_path):
    for name in ("sales", "grants", "targets", "payroll"):
        shutil.copy(FIXTURES / f"{name}.csv", tmp_path / f"{name}.csv")
    uris = "\n".join(str(tmp_path / f"{n}.csv") for n in ("sales", "grants", "targets", "payroll"))
    _check(lambda: DuckDBClient(uris=uris))


@pytest.mark.skipif(not _QVD_BIN.is_file(), reason="qvd2parquet binary not built (cargo build --release in tools/qvd2parquet)")
def test_qvd_exceptions_see_every_row_and_nothing_more(tmp_path, monkeypatch):
    import app.data_sources.clients.qvd_client as qvd_client

    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", str(_QVD_BIN))
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")
    pattern = str(FIXTURES / "*.qvd")
    asyncio.run(qvd_client.QVDClient(pattern).awarm_all())
    _check(lambda: qvd_client.QVDClient(pattern))


def test_policy_without_exceptions_is_unchanged():
    """An existing policy (no `row_exemptions`) parses, serializes and matches nobody."""
    plain = CompanyPolicy.model_validate(BASE)
    assert plain.row_exemptions == ()
    for identity, _ in _people().values():
        assert row_exemption(plain, identity) is None


@pytest.mark.parametrize("exemptions", [
    [dict(principal_type="user", principal_id=DANA)] * 2,                              # listed twice
    [dict(principal_type="team", principal_id=DANA)],                                  # unknown kind
    [dict(principal_type="group", principal_id="Auditors; DROP")],                     # not an id
    [dict(principal_type="group", principal_id="")],
    [dict(principal_type="user", principal_id=DANA, values=["*"])],                    # extra field
    [dict(principal_type="user", principal_id=f"u{i}") for i in range(101)],           # too many
])
def test_malformed_exceptions_are_rejected(exemptions):
    with pytest.raises(ValidationError):
        CompanyPolicy.model_validate(dict(BASE, row_exemptions=exemptions))
