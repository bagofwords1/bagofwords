"""Company-filtered (protected) code execution keeps the built-in BOW source.

When any client in a run is company-filtered, the sandbox hands the code only
the protected clients. The built-in BOW client is the one exception: it must
stay reachable, or every BOW usage question asked in a folder that also holds
a company-filtered source fails with KeyError. Every other unprotected client
is still withheld, and the exception follows the client's type, not its key.
"""
from __future__ import annotations

import pandas as pd
import pytest

from app.ai.code_execution.code_execution import StreamingCodeExecutor
from app.ai.code_execution.sandbox.runner import SandboxExecutionError
from app.data_sources.clients.bow_client import BowClient


class _StubBow(BowClient):
    """A BowClient whose service boundary returns fixed rows."""

    def __init__(self, rows):
        self._rows = rows

    def execute_query(self, query=None, *args, **kwargs):
        return pd.DataFrame(self._rows)


class _Client:
    def __init__(self, rows, company_filtered=False):
        self._rows = rows
        self.company_filtered = company_filtered

    def execute_query(self, query=None, *args, **kwargs):
        return pd.DataFrame(self._rows)


def _run(code, clients):
    return StreamingCodeExecutor(organization_settings=None).execute_code(
        code=code, ds_clients=clients, excel_files=[]
    )


def _reads(key):
    return (
        "def generate_df(ds_clients, excel_files):\n"
        f"    return ds_clients[{key!r}].execute_query({{'dataset': 'runs'}})\n"
    )


@pytest.mark.parametrize("protected_key", ["erp", "finance:prod", "warehouse"])
def test_bow_is_reachable_next_to_a_company_filtered_client(protected_key):
    rows = {"user_name": ["u1", "u2", "u3"], "query_count": [4, 2, 9]}
    clients = {
        "bow": _StubBow(rows),
        protected_key: _Client({"x": [1]}, company_filtered=True),
    }

    df, _, _ = _run(_reads("bow"), clients)

    assert list(df.columns) == ["user_name", "query_count"]
    assert df["query_count"].tolist() == [4, 2, 9]


def test_protected_client_and_bow_are_both_reachable_in_one_run():
    clients = {
        "bow": _StubBow({"n": [1]}),
        "finance": _Client({"amount": [10, 20]}, company_filtered=True),
    }
    code = (
        "def generate_df(ds_clients, excel_files):\n"
        "    a = ds_clients['finance'].execute_query('SELECT amount FROM t')\n"
        "    b = ds_clients['bow'].execute_query({'dataset': 'runs'})\n"
        "    return pd.DataFrame({'rows': [len(a), len(b)]})\n"
    )

    df, _, _ = _run(code, clients)

    assert df["rows"].tolist() == [2, 1]


@pytest.mark.parametrize("plain_key", ["postgres:main", "sales", "bow"])
def test_other_unprotected_clients_are_still_withheld(plain_key):
    # "bow" as a key on a client that is not the BOW source is withheld too:
    # the exception is the client's type, never its name.
    clients = {
        plain_key: _Client({"secret": [1]}),
        "finance": _Client({"amount": [1]}, company_filtered=True),
    }

    with pytest.raises(SandboxExecutionError) as ei:
        _run(_reads(plain_key), clients)

    assert ei.value.exc_type == "KeyError"


def test_without_a_protected_client_every_client_is_reachable():
    clients = {"bow": _StubBow({"n": [1, 2]}), "sales": _Client({"v": [5]})}

    df, _, _ = _run(_reads("sales"), clients)

    assert df["v"].tolist() == [5]
