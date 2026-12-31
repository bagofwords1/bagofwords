"""A limit on opening a database connection.

A firewall that drops packets, or a port where something else listens, accepts
the TCP connection and then says nothing. The drivers wait for the first answer
forever unless told otherwise, so "Test connection" never came back and each
try kept a worker thread. The limit covers connecting and signing in only: a
query runs as long as its own limits allow.
"""
from typing import Any, Dict

from sqlalchemy.engine import URL

# Long enough for a paused cloud database to wake up; the Redshift client's
# default as well.
CONNECT_TIMEOUT_SECONDS = 30


def postgres_connect_args(url: URL) -> Dict[str, Any]:
    """libpq's ``connect_timeout``, unless the connection sets its own (an
    option after the database name)."""
    if "connect_timeout" in url.query:
        return {}
    return {"connect_timeout": CONNECT_TIMEOUT_SECONDS}


def pymysql_connect_args(url: URL) -> Dict[str, Any]:
    """PyMySQL's own ``connect_timeout`` ends with the TCP connect: the server's
    greeting is read without a limit. A read limit covers the sign-in, and
    ``lift_pymysql_read_timeout`` (the engine's ``on_connect``) takes it off
    again before any query. A connection that sets ``read_timeout`` keeps it."""
    if "read_timeout" in url.query:
        return {}
    return {"read_timeout": CONNECT_TIMEOUT_SECONDS}


def lift_pymysql_read_timeout(url: URL):
    """``on_connect`` hook for an engine built with ``pymysql_connect_args``."""
    if "read_timeout" in url.query:
        return None

    def on_connect(dbapi_connection, _connection_record) -> None:
        # Applied by the driver before every read, so this is all it takes.
        dbapi_connection._read_timeout = None

    return on_connect


def connect_error(exc: BaseException, host: Any, port: Any) -> str:
    """The message for a failed connect: a plain sentence when the server never
    answered, the driver's own text otherwise."""
    text = str(getattr(exc, "orig", None) or exc)
    if "timed out" in text or "timeout expired" in text:  # PyMySQL, libpq
        return (f"The database server at {host}:{port} did not answer in time. "
                "Check the host and port, and that a firewall is not blocking the connection.")
    return str(exc)
