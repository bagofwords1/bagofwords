#!/usr/bin/env python3
"""A local AWS for the Athena connector: Glue catalog + Athena that runs queries.

moto serves Glue, S3, STS and the Athena API, but its Athena never executes
SQL. This wraps it so `StartQueryExecution` runs the query in DuckDB over the
seeded Glue catalog and writes the result CSV where awswrangler reads it. DuckDB's
own `information_schema` stands in for Athena's (same `schemata` / `tables` /
`columns` names and key columns), so catalog questions get real answers.

Not part of the backend environment (moto's server extra is not a dependency):

    uv venv /tmp/fake-aws && uv pip install --python /tmp/fake-aws/bin/python \
        'moto[server,glue,athena,s3,sts]' duckdb boto3
    /tmp/fake-aws/bin/python tools/agent/fake_aws_athena.py --port 5055

Then start the backend with `AWS_ENDPOINT_URL=http://127.0.0.1:5055` and create
an Athena connection: region us-east-1, any access/secret key, S3 output
`s3://athena-results/out/`, databases from CATALOG below.
"""
import argparse
import csv
import io
import time

import boto3
import duckdb
from moto.athena.models import AthenaBackend, QueryResults
from moto.s3.models import s3_backends
from moto.server import ThreadedMotoServer

BUCKET = "athena-results"
CATALOG = {
    "acme_db": {
        "assets": ([("id", "int"), ("name", "string")], [(1, "laptop"), (2, "router")]),
        "users": ([("id", "int"), ("email", "string")], [(1, "ana@example.com")]),
    },
    "globex_db": {
        "assets": ([("id", "int"), ("name", "string")], [(7, "server")]),
        "alerts": ([("id", "int"), ("severity", "string")], [(1, "high"), (2, "low")]),
    },
    # Never listed in a connection's Database setting: shows what information_schema reveals.
    "billing_db": {"costs": ([("id", "int"), ("amount", "double")], [(1, 9.5)])},
}
DUCK_TYPES = {"int": "INTEGER", "string": "VARCHAR", "double": "DOUBLE"}
ATHENA_TYPES = {"INTEGER": "integer", "BIGINT": "bigint", "DOUBLE": "double"}


def engine() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute("ATTACH ':memory:' AS awsdatacatalog")
    con.execute("USE awsdatacatalog")
    for database, tables in CATALOG.items():
        con.execute(f'CREATE SCHEMA "{database}"')
        for table, (columns, rows) in tables.items():
            cols = ", ".join(f'"{n}" {DUCK_TYPES[t]}' for n, t in columns)
            con.execute(f'CREATE TABLE "{database}"."{table}" ({cols})')
            if rows:
                marks = ", ".join("?" * len(columns))
                con.executemany(f'INSERT INTO "{database}"."{table}" VALUES ({marks})', rows)
    return con


def seed_glue(endpoint: str) -> None:
    kw = dict(endpoint_url=endpoint, region_name="us-east-1", aws_access_key_id="k", aws_secret_access_key="s")
    boto3.client("s3", **kw).create_bucket(Bucket=BUCKET)
    glue = boto3.client("glue", **kw)
    for database, tables in CATALOG.items():
        glue.create_database(DatabaseInput={"Name": database})
        for table, (columns, _rows) in tables.items():
            glue.create_table(DatabaseName=database, TableInput={
                "Name": table,
                "StorageDescriptor": {
                    "Columns": [{"Name": n, "Type": t} for n, t in columns],
                    "Location": f"s3://data/{database}/{table}/",
                },
                "PartitionKeys": [],
            })


def patch_athena(con: duckdb.DuckDBPyConnection) -> None:
    original = AthenaBackend.start_query_execution

    def start_query_execution(self, query, context, config, workgroup, execution_parameters):
        exec_id = original(self, query, context, config, workgroup, execution_parameters)
        database = (context or {}).get("Database") if isinstance(context, dict) else None
        print(f"[athena] db={database} sql={query}", flush=True)
        cursor = con.cursor()
        cursor.execute("USE awsdatacatalog" + (f'."{database}"' if database else ""))
        try:
            cursor.execute(query)
            names = [d[0] for d in cursor.description]
            types = [ATHENA_TYPES.get(str(d[1]), "varchar") for d in cursor.description]
            rows = cursor.fetchall()
        except Exception as e:  # surfaced as an empty result; the log names the cause
            print(f"[athena] FAILED: {e}", flush=True)
            names, types, rows = ["error"], ["varchar"], [(str(e),)]
        out = io.StringIO()
        writer = csv.writer(out, quoting=csv.QUOTE_ALL)
        writer.writerow(names)
        writer.writerows([["" if v is None else v for v in row] for row in rows])
        location = self.executions[exec_id].config["OutputLocation"]
        bucket, key = location[len("s3://"):].split("/", 1)
        s3_backends[self.account_id]["aws"].put_object(bucket, key, out.getvalue().encode())
        self.query_results[exec_id] = QueryResults(
            rows=[{"Data": [{"VarCharValue": n} for n in names]}]
            + [{"Data": [{"VarCharValue": str(v)} for v in row]} for row in rows],
            column_info=[
                {"CatalogName": "hive", "SchemaName": "", "TableName": "", "Name": n, "Label": n,
                 "Type": t, "Precision": 0, "Scale": 0, "Nullable": "UNKNOWN", "CaseSensitive": False}
                for n, t in zip(names, types)
            ],
        )
        return exec_id

    AthenaBackend.start_query_execution = start_query_execution


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5055)
    args = parser.parse_args()
    patch_athena(engine())
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=args.port, verbose=False)
    server.start()
    seed_glue(f"http://127.0.0.1:{args.port}")
    print(f"fake AWS on http://127.0.0.1:{args.port} (databases: {', '.join(CATALOG)})", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
