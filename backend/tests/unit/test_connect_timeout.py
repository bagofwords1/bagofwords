"""Opening a database connection is limited in time; a slow query is not."""
import socket
import struct
import threading
import time

import pytest

from app.data_sources.clients import _connect_timeout
from app.data_sources.clients.mariadb_client import MariadbClient
from app.data_sources.clients.mysql_client import MysqlClient
from app.data_sources.clients.postgresql_client import PostgresqlClient
from app.data_sources.engine_pool import ephemeral

# libpq rounds anything lower up to 2 seconds.
LIMIT_SECONDS = 2


@pytest.fixture(autouse=True)
def short_limit(monkeypatch):
    monkeypatch.setattr(_connect_timeout, "CONNECT_TIMEOUT_SECONDS", LIMIT_SECONDS)


@pytest.fixture
def serve():
    """Run ``handler(connection)`` for each connection to a local port."""
    server = socket.create_server(("127.0.0.1", 0))
    accepted = []

    def start(handler):
        def loop():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                accepted.append(conn)
                threading.Thread(target=handler, args=(conn,), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()
        return server.getsockname()[1]

    yield start
    server.close()
    for conn in accepted:
        conn.close()


@pytest.mark.parametrize("client_class", [PostgresqlClient, MysqlClient, MariadbClient])
def test_a_server_that_never_answers_fails_the_connection_test_in_time(serve, client_class):
    port = serve(lambda conn: None)
    client = client_class(host="127.0.0.1", port=port, database="d", user="u", password="p")

    started = time.monotonic()
    result = client.test_connection()

    assert result["success"] is False
    assert f"127.0.0.1:{port}" in result["message"]
    # Generous: only "never" is wrong. Without a limit this does not return.
    assert time.monotonic() - started < LIMIT_SECONDS * 5


def _mysql_server(query_seconds):
    """The least of a MySQL server PyMySQL and SQLAlchemy will talk to: a
    greeting, then one row ("8") for every SELECT and OK for the rest."""
    ok, eof = b"\x00\x00\x00\x02\x00\x00\x00", b"\xfe\x00\x00\x02\x00"
    column = (b"\x03def\x00\x00\x00\x01v\x01v" + b"\x0c" + struct.pack("<HIBHB", 45, 80, 0xFD, 0, 0) + b"\x00\x00")
    greeting = (
        b"\x0a8.0.0\x00" + struct.pack("<I", 1) + b"12345678\x00"
        + struct.pack("<H", 0xF7FF) + b"\x2d" + struct.pack("<HH", 2, 0x0008)
        + b"\x15" + b"\x00" * 10 + b"123456789012\x00" + b"mysql_native_password\x00"
    )

    def handler(conn):
        def send(sequence, *payloads):
            conn.sendall(b"".join(
                struct.pack("<I", len(p))[:3] + bytes([sequence + i]) + p for i, p in enumerate(payloads)))

        try:
            send(0, greeting)
            reader = conn.makefile("rb")
            while header := reader.read(4):
                body = reader.read(int.from_bytes(header[:3], "little"))
                if b"SLOW" in body:
                    time.sleep(query_seconds)
                if body[1:7].upper() == b"SELECT":
                    send(header[3] + 1, b"\x01", column, eof, b"\x018", eof)
                else:
                    send(header[3] + 1, ok)
        except OSError:
            pass

    return handler


@pytest.mark.parametrize("client_class", [MysqlClient, MariadbClient])
def test_a_query_slower_than_the_connect_limit_finishes(serve, client_class):
    port = serve(_mysql_server(LIMIT_SECONDS + 1))
    client = client_class(host="127.0.0.1", port=port, database="d", user="u", password="p")

    with ephemeral():
        rows = client.execute_query("SELECT 'SLOW' AS v")

    assert rows["v"].tolist() == ["8"]
