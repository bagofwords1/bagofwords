"""Listed values: a rule that names, in the rule itself, which values of the
filter column each reader sees ("x@x.com sees customer 2"), with no grant table
in the warehouse and no member attribute."""
import sqlite3

import pytest
from pydantic import ValidationError

from app.data_sources.clients.sqlite_client import SqliteClient
from app.data_sources.fabric_company_rls import CompanyPolicy, PolicyRefusal, explain_no_access
from app.data_sources.fast.rls import Identity


def _policy(**rule):
    return CompanyPolicy.model_validate({"tables": [{"table": "orders", "company_column": "id", **rule}]})


LISTED = [
    {"readers": {"source": "user.email", "values": ["X@X.com"]}, "values": ["2"]},
    {"readers": {"source": "groups", "values": ["Finance"]}, "values": ["3", "4"]},
]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "orders.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE orders(id INTEGER, customer TEXT, amount INTEGER);
            INSERT INTO orders VALUES (1, 'acme', 10), (2, 'globex', 20), (3, 'initech', 30),
                                      (4, 'umbrella', 40), (22, 'hooli', 50);
        """)
    return str(path)


def _read(path, policy, identity, sql="SELECT id FROM orders ORDER BY id"):
    client = SqliteClient(path)
    client.validate_company_policy(policy)
    client.bind_company_reader(policy, identity.email or "", identity)
    return [row[0] for row in client.execute_query(sql).values.tolist()]


def test_each_reader_sees_only_the_values_listed_for_them(db):
    policy = _policy(row_values=LISTED)
    assert policy.tables[0].uses_grant_table is False
    # Emails match without case; a numeric key matches its listed text exactly (2, not 22).
    assert _read(db, policy, Identity(user_id="u1", email="x@x.com")) == [2]
    assert _read(db, policy, Identity(user_id="u2", email="f@x.com", group_names={"Finance"})) == [3, 4]
    # Entries add up for a reader that several of them name.
    both = Identity(user_id="u3", email="x@x.com", group_names={"Finance"})
    assert _read(db, policy, both) == [2, 3, 4]
    # Nobody else sees a row, however the query is written.
    other = Identity(user_id="u4", email="y@x.com")
    assert _read(db, policy, other) == []
    assert _read(db, policy, other, "SELECT COUNT(*) FROM orders o WHERE o.id IN (SELECT id FROM orders)") == [0]


def test_a_value_is_bound_never_pasted_into_sql(db):
    policy = _policy(row_values=[{"readers": {"source": "user.email", "values": ["x@x.com"]},
                                  "values": ["2' OR '1'='1"]}])
    assert _read(db, policy, Identity(user_id="u1", email="x@x.com")) == []


def test_a_reader_with_no_listed_values_is_told_exactly_why(db):
    policy = _policy(row_values=LISTED)
    with pytest.raises(PolicyRefusal, match="its access rule lists no id values for you"):
        explain_no_access("SELECT * FROM orders", policy, Identity(user_id="u4", email="y@x.com"), "sqlite",
                          lambda rule: True)
    # A listed reader passes the check.
    explain_no_access("SELECT * FROM orders", policy, Identity(user_id="u1", email="x@x.com"), "sqlite",
                      lambda rule: True)


@pytest.mark.parametrize("rule", [
    {"row_values": LISTED, "row_attribute": "custom.ids"},
    {"row_values": LISTED, "source": "orders"},
    {"row_values": [{"readers": {"source": "user.email", "values": ["x@x.com"]}, "values": []}]},
    {"row_values": [{"readers": {"source": "user.email", "values": []}, "values": ["2"]}]},
    {"row_values": [{"readers": {"source": "nonsense", "values": ["a"]}, "values": ["2"]}]},
])
def test_invalid_listed_values_are_refused(rule):
    with pytest.raises(ValidationError):
        _policy(**rule)


def test_listed_values_need_a_filter_column():
    with pytest.raises(ValidationError):
        CompanyPolicy.model_validate({"tables": [{"table": "orders", "row_values": LISTED}]})


def test_listed_values_need_no_grant_table():
    # A policy made only of listed-value rules validates without any grant-table mapping.
    policy = _policy(row_values=LISTED)
    assert policy.grants_table is None
