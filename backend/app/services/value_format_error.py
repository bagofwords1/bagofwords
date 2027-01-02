"""Did a saved query fail because a value its reader entered has the wrong format?

The text of a failed run is withheld from the reader: it can quote the owner's
SQL and other people's values. What the reader can act on is safe to say,
though: that a date or number they typed was not accepted, and which one. This
reads the failure and returns only that, never any of its text.
"""
import re
from typing import Optional

# How databases and Python say "this text is not a date / a number".
_FORMAT_ERRORS = re.compile(
    "|".join((
        r"invalid input syntax for (?:type )?\S+",                # PostgreSQL 22P02, 22007
        r"date/time field value out of range",                    # PostgreSQL 22008
        r"conversion failed when converting",                     # SQL Server
        r"resulted in an out-of-range value",                     # SQL Server
        r"error converting data type",                            # SQL Server
        r"incorrect (?:date|time|datetime|timestamp|integer|decimal|double) value",  # MySQL
        r"(?:date|time|timestamp|numeric value) '[^']*' is not recognized",          # Snowflake
        r"invalid (?:date|time|timestamp|datetime)\b",            # BigQuery, Snowflake
        r"could not cast literal|cannot parse|cast_invalid_input|could not parse",   # BigQuery, ClickHouse, Databricks
        r"ora-018[0-9]{2}|ora-01722",                             # Oracle
        r"(?:date|time|timestamp) field value out of range|conversion error",        # DuckDB
        r"does not match format|unconverted data remains",        # datetime.strptime
        r"invalid isoformat string|day is out of range for month|month must be in 1\.\.12",
        r"could not convert string to (?:float|int)|invalid literal for (?:int|float)\(\)",
        r"unable to parse string|out of bounds nanosecond|unknown (?:string|datetime string) format",  # pandas
    )),
    re.IGNORECASE,
)


def _texts(exc: Optional[BaseException]) -> list[str]:
    out: list[str] = []
    while exc is not None and len(out) < 5:
        out.append(str(getattr(exc, "message", None) or exc))
        exc = exc.__cause__ or exc.__context__
    return out


def refused_value(exc: BaseException, entered: Optional[dict]) -> Optional[str]:
    """None: not a format failure, or the reader entered no text. Otherwise the
    name of the parameter whose value the failure quotes, or "" when it quotes
    none of them (or several)."""
    texts = {str(k): v for k, v in (entered or {}).items() if isinstance(v, str) and v.strip()}
    messages = _texts(exc)
    if not texts or not any(_FORMAT_ERRORS.search(m) for m in messages):
        return None
    quoted = [name for name, value in texts.items()
              if any(f"{q}{value}{q}" in m for m in messages for q in ("'", '"'))]
    return quoted[0] if len(quoted) == 1 else ""
