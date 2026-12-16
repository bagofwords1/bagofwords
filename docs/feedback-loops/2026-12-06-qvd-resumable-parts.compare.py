"""Compare two Parquet files row for row, in order.

    uv run python ../docs/feedback-loops/2026-12-06-qvd-resumable-parts.compare.py A.parquet B.parquet

Prints JSON with row counts, whether the schemas match, and the number of rows
that differ when the files are lined up by row position (0 = identical, no
gaps, no duplicates, same order). Exits 1 when they differ.
"""
import json
import sys

import duckdb


def main() -> None:
    a, b = sys.argv[1], sys.argv[2]
    con = duckdb.connect()
    schema = lambda p: con.sql(f"describe select * from read_parquet('{p}')").fetchall()  # noqa: E731
    count = lambda p: con.sql(f"select count(*) from read_parquet('{p}')").fetchone()[0]  # noqa: E731
    # Line rows up by position (file_row_number) and compare a hash of each
    # whole row (the row as a struct, which includes every column).
    differing = con.sql(f"""
        with a as (select file_row_number as rn, hash(t) as h
                   from read_parquet('{a}', file_row_number = true) t),
             b as (select file_row_number as rn, hash(t) as h
                   from read_parquet('{b}', file_row_number = true) t)
        select count(*) from a full outer join b using (rn)
        where a.h is distinct from b.h
    """).fetchone()[0]
    result = {
        "rows": [count(a), count(b)],
        "schema_equal": schema(a) == schema(b),
        "rows_differing_by_position": differing,
    }
    print(json.dumps(result))
    sys.exit(0 if result["schema_equal"] and differing == 0 and result["rows"][0] == result["rows"][1] else 1)


if __name__ == "__main__":
    main()
