"""Live row and column policy entry points for SQLAlchemy-backed sources."""

import pandas as pd
from app.data_sources.clients._pg_session import prepare_pg_session, verify_pg_session_after
from app.data_sources.policy_history import record_protected_execution

from app.data_sources.fabric_company_rls import PolicyMappingError, protect_query, require_policy_columns


class CatalogReaderGuard:
    """A protected connection's server-side catalog reader.

    Connection tests, shared schema refreshes and the status sweep run with the
    organization's saved credentials and no viewer. They need the connection and
    its catalog, never rows: every data entry point refuses on this reader.
    """
    _catalog_only = False

    def bind_catalog_reader(self):
        if getattr(self, "_company_reader", None) is not None or self._catalog_only:
            raise ValueError("Reader already bound")
        self._catalog_only = True

    def refuse_catalog_reader(self):
        if self._catalog_only:
            raise ValueError("Data queries are unavailable on a protected catalog reader")


class ProtectedSql(CatalogReaderGuard):
    _company_reader = None

    @property
    def company_filtered(self):
        return self._company_reader is not None

    def bind_company_reader(self, policy, employee, identity=None):
        if self.company_filtered or self._catalog_only:
            raise ValueError("Reader already bound")
        self._company_reader = policy, employee, identity

    def connect(self, *args, **kwargs):
        if self.company_filtered:
            raise ValueError("Raw connections are unavailable to protected readers")
        return self._policy_session(*args, **kwargs)

    def _read_session(self):
        if self.policy_dialect == "postgres":
            return self._policy_session(read_only=True)
        return self._policy_session()

    def _execute_protected(self, conn, statement, bindings):
        if self.policy_dialect != "postgres":
            return conn.exec_driver_sql(statement, bindings)
        prepare_pg_session(conn, statement)
        try:
            return conn.exec_driver_sql(statement, bindings)
        finally:
            verify_pg_session_after(conn)

    def has_company_grant(self, rule):
        self.refuse_catalog_reader()
        from app.data_sources.fabric_company_rls import protect_query

        policy, employee, identity = self._company_reader
        statement, bindings = protect_query(
            f"SELECT * FROM {rule.table}",
            policy,
            employee,
            identity=identity,
            dialect=getattr(self, "policy_dialect", "fabric"),
            grant_probe=True,
        )
        with self._read_session() as conn:
            return bool(self._execute_protected(conn, statement, bindings).scalar_one())

    @record_protected_execution
    def execute_company_query(self, sql, policy, employee, identity=None, *, preview_columns=None):
        self.refuse_catalog_reader()
        if self.company_filtered and self._company_reader != (policy, employee, identity):
            raise ValueError("Reader mismatch")
        from app.data_sources.policy_history import record_policy

        record_policy(policy)
        from app.data_sources.fabric_company_rls import PolicyRefusal, explain_no_access, explains_no_access
        try:
            text, bindings = protect_query(sql, policy, employee, identity=identity, dialect=self.policy_dialect, preview_columns=preview_columns, query_values=getattr(self, "_protected_query_values", None))
            if preview_columns is None and explains_no_access():
                explain_no_access(sql, policy, identity, self.policy_dialect, self.has_company_grant)
            with self._read_session() as conn:
                record_policy(policy, text)
                result = self._execute_protected(conn, text, bindings)
                columns = [field[0] for field in result.cursor.description]
                return pd.DataFrame.from_records(result.fetchall(), columns=columns)
        except PolicyRefusal:
            # Decided from the reader's own SQL and the published rule: safe to show.
            raise
        except Exception:
            # Database errors can echo row values the reader may not see.
            raise ValueError("Protected query unavailable") from None

    def validate_company_policy(self, policy):
        self._validated_policy_catalog(policy)

    def _validated_policy_catalog(self, policy):
        from sqlalchemy import inspect

        with self._read_session() as conn:
            catalog = inspect(conn)
            schemas = {}
            base_tables = {}
            for name in [r.table for r in policy.tables] + ([policy.grants_table] if policy.grants_table else []):
                schema, table = name.split(".")
                if self.policy_dialect == "oracle":
                    rows = conn.exec_driver_sql(
                        "SELECT c.column_name, c.data_type FROM all_tab_columns c "
                        "JOIN all_tables t ON t.owner=c.owner AND t.table_name=c.table_name "
                        "WHERE c.owner=:owner AND c.table_name=:name ORDER BY c.column_id",
                        {"owner": schema, "name": table},
                    )
                    schemas[name] = dict(rows.fetchall())
                    if not schemas[name]:
                        raise PolicyMappingError(f"Choose an existing base table for {name}.")
                    continue
                if schema not in base_tables:
                    base_tables[schema] = set(catalog.get_table_names(schema=schema))
                if table not in base_tables[schema]:
                    raise PolicyMappingError(f"Choose an existing base table for {name}.")
                schemas[name] = {c["name"]: c["type"] for c in catalog.get_columns(table, schema=schema)}
            for rule in policy.tables:
                fields = schemas[rule.table]
                require_policy_columns(rule.table, fields, [rule.company_column, *(rule.columns or {})])
                if rule.uses_grant_table:
                    grants = schemas[policy.grants_table]
                    require_policy_columns(policy.grants_table, grants, [policy.employee_column, policy.source_column, policy.company_column])
                    if str(grants[policy.company_column]) != str(fields[rule.company_column]):
                        raise PolicyMappingError(f"The filter column on {rule.table} must match the type of {policy.grants_table}.{policy.company_column}.")
            return schemas
