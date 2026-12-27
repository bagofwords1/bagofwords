"""KMS Lighthouse connector contract against the in-process mock KMS API.

The mock (tools/kms_lighthouse/mock_kms_server.py) is the remote boundary: a
real HTTP server on a real socket speaking the KMS Lighthouse public API
shapes, with per-user visibility, cookie and/or token sessions and pasted API
tokens. Everything on our side (client, schemas, registry) runs for real.
"""
import importlib
import importlib.util
import json
import logging
import socket
import sys
import threading
import uuid
from pathlib import Path

import pydantic
import pytest

from app.ai.tools.implementations._file_tool_common import _AUTH_ERROR_MARKERS
from app.data_sources.clients import kms_lighthouse_client as kc
from app.data_sources.clients._file_source_common import FileTooLargeError, GlobScopeError
from app.data_sources.clients.base import SearchStopped
from app.schemas.data_source_registry import REGISTRY, is_overlay_auth

_MOCK_PATH = Path(__file__).resolve().parents[3] / "tools" / "kms_lighthouse" / "mock_kms_server.py"


def _load_mock():
    if "kms_lighthouse_mock" in sys.modules:
        return sys.modules["kms_lighthouse_mock"]
    spec = importlib.util.spec_from_file_location("kms_lighthouse_mock", _MOCK_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["kms_lighthouse_mock"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def kms_server():
    mock = _load_mock()
    server = mock.make_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    yield {"mock": mock, "base_url": f"http://{host}:{port}", "port": port}
    server.shutdown()
    server.server_close()


@pytest.fixture
def kms(kms_server):
    # The client's process-level session pool (ADR-6) would otherwise carry
    # sessions and login holds from one test into the next.
    kc.clear_session_cache()
    kms_server["mock"].reset()
    yield kms_server
    kms_server["mock"].reset()
    kc.clear_session_cache()


def client(kms, user="alice", **kw):
    """A userpass client for a mock user (pass password=... to override)."""
    mock = kms["mock"]
    kw.setdefault("password", mock.USERS[user]["password"] if user in mock.USERS else "not-a-user-pass")
    kw.setdefault("base_url", kms["base_url"])
    kw.setdefault("allow_http", True)
    return kc.KmsLighthouseClient(username=user, **kw)


def token_client(kms, user="alice", **kw):
    """A pasted-token client for a mock user."""
    mock = kms["mock"]
    token = next(t for t, u in mock.TOKENS.items() if u == user)
    kw.setdefault("api_token", token)
    kw.setdefault("base_url", kms["base_url"])
    kw.setdefault("allow_http", True)
    return kc.KmsLighthouseClient(**kw)


def _rows(kms, path_suffix):
    mock = kms["mock"]
    return [row for row in mock.REQUEST_LOG if row[2] == mock.PREFIX + path_suffix]


def _no_marker(text):
    low = text.lower()
    return [m for m in _AUTH_ERROR_MARKERS if m in low]


@pytest.fixture
def raw_kms():
    """A real socket that answers every request with one canned (possibly broken) HTTP response.

    Some transport failures (a cut-off body, a bad gzip stream, duplicate
    cookies) cannot come out of http.server, so this boundary writes the bytes.
    """
    kc.clear_session_cache()   # a reused port must not inherit another test's pooled session
    state = {"response": b"", "requests": []}
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(0.1)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                data = b""
                try:
                    while b"\r\n\r\n" not in data:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    state["requests"].append(data.decode("latin-1"))
                    conn.sendall(state["response"])
                except OSError:
                    pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield {"base_url": f"http://127.0.0.1:{listener.getsockname()[1]}", "state": state}
    stop.set()
    thread.join(2)
    listener.close()


def _http_200(body: bytes, *headers: str, length: int | None = None) -> bytes:
    head = ["HTTP/1.1 200 OK", "Content-Type: application/json",
            f"Content-Length: {len(body) if length is None else length}", "Connection: close", *headers]
    return ("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body


def test_registry_contract():
    entry = REGISTRY["kms_lighthouse"]
    assert entry.type == "kms_lighthouse"
    assert entry.category == "files" and entry.data_shape == "files"
    assert entry.catalog_ownership == "none"
    assert entry.catalog_nouns == ("document", "documents")
    assert entry.requires_license == "enterprise"
    variants = entry.credentials_auth.by_auth
    assert set(variants) == {"userpass", "token", "secret_key"}
    assert entry.credentials_auth.default == "token", "the password login is undocumented: never the default"
    for name, variant in variants.items():
        # The secret key is the organization's: only an admin configures it, and no member may submit one.
        assert variant.scopes == (["system"] if name == "secret_key" else ["system", "user"])
        assert not is_overlay_auth("kms_lighthouse", name)
    # Signing members in by email leaves no shared identity, so each person's file list is their own.
    assert variants["secret_key"].member_identity == "email"
    assert variants["secret_key"].catalog_ownership == "per_user"
    assert all(variants[name].member_identity is None for name in ("userpass", "token"))
    module_path, cls_name = entry.client_path.rsplit(".", 1)
    assert getattr(importlib.import_module(module_path), cls_name) is kc.KmsLighthouseClient

    valid = {"userpass": {"username": "alice", "password": "pw"}, "token": {"api_token": "tok"},
             "secret_key": {"secret_key": "key"}}
    for name, variant in variants.items():
        for field in valid[name]:
            for blank in ("", "   "):
                with pytest.raises(pydantic.ValidationError):
                    variant.schema(**{**valid[name], field: blank})
        dumped = variant.schema(**valid[name], base_url="http://169.254.169.254", allow_http=True).model_dump()
        assert dumped == valid[name]


def test_pasted_token_is_trimmed_and_must_be_plain_text():
    schema = REGISTRY["kms_lighthouse"].credentials_auth.by_auth["token"].schema
    # A copied token often carries a trailing newline or spaces: they are trimmed.
    assert schema(api_token="  alice-api-token-1\n").model_dump() == {"api_token": "alice-api-token-1"}
    for bad in ("two words", "tok​zero-width", "“smart-quoted”", "tab\tinside", "café"):
        with pytest.raises(pydantic.ValidationError):
            schema(api_token=bad)


_SECRET_PW = "s3cret-" + uuid.uuid4().hex


@pytest.mark.parametrize("case", [
    "no_credentials", "username_without_password", "http_without_allow_http", "userinfo",
    "query", "fragment", "prefix_with_dotdot", "prefix_with_bad_chars", "base_path_not_prefix",
    "whitespace_username", "whitespace_password", "allow_http_as_text_false", "empty_userinfo",
    "colon_only_userinfo", "port_out_of_range", "port_not_a_number", "space_in_host", "unclosed_ipv6",
])
def test_invalid_configuration_is_rejected(kms, case):
    base, port = kms["base_url"], kms["port"]
    kwargs = {"base_url": base, "allow_http": True, "username": "alice", "password": "alice-kms-pass"}
    if case == "no_credentials":
        kwargs.pop("username"), kwargs.pop("password")
    elif case == "username_without_password":
        kwargs["password"] = ""
    elif case == "whitespace_username":
        kwargs["username"] = "   "
    elif case == "whitespace_password":
        kwargs["password"] = " \t "
    elif case == "http_without_allow_http":
        kwargs["allow_http"] = False
    elif case == "allow_http_as_text_false":
        # An unvalidated config dict may carry the text "false".
        kwargs["allow_http"] = "false"
    elif case == "userinfo":
        kwargs["base_url"] = f"http://alice:{_SECRET_PW}@127.0.0.1:{port}"
    elif case == "empty_userinfo":
        kwargs["base_url"] = f"http://@127.0.0.1:{port}"
    elif case == "colon_only_userinfo":
        kwargs["base_url"] = f"http://:@127.0.0.1:{port}"
    elif case == "port_out_of_range":
        kwargs["base_url"] = "http://127.0.0.1:99999"
    elif case == "port_not_a_number":
        kwargs["base_url"] = "http://127.0.0.1:80a"
    elif case == "space_in_host":
        kwargs["base_url"] = "http://kms example.com"
    elif case == "unclosed_ipv6":
        kwargs["base_url"] = "http://[::1"
    elif case == "query":
        kwargs["base_url"] = base + "/?tenant=1"
    elif case == "fragment":
        kwargs["base_url"] = base + "/#top"
    elif case == "prefix_with_dotdot":
        kwargs["api_prefix"] = "/kms/../api"
    elif case == "prefix_with_bad_chars":
        kwargs["api_prefix"] = "/kms/lh api?x=1"
    elif case == "base_path_not_prefix":
        kwargs["base_url"] = base + "/somewhere/else"
    with pytest.raises(kc.KmsError) as info:
        kc.KmsLighthouseClient(**kwargs)
    assert _SECRET_PW not in str(info.value) and _SECRET_PW not in repr(info.value)
    assert info.value.__context__ is None and info.value.__cause__ is None
    # The tool layer turns any message with an auth marker into "sign in again".
    assert _no_marker(str(info.value)) == []
    assert kms["mock"].REQUEST_LOG == []


def test_text_flags_from_an_unvalidated_config_are_read_as_text(kms):
    shown = client(kms, include_offline="false").description
    assert "Only Online content is shown" in shown
    assert "Online and offline content is shown" in client(kms, include_offline="true").description


@pytest.mark.parametrize("case,expected_method,expected_logins", [
    ("userpass_with_leftover_token", "userpass", 1),
    ("token_with_leftover_userpass", "token", 0),
    ("userpass_named_but_only_a_token_row", "token", 0),
    ("no_auth_type_with_userpass", "userpass", 1),
    ("no_auth_type_with_token", "token", 0),
    ("no_auth_type_with_both_kinds", "token", 0),
])
def test_auth_variant_follows_auth_type_when_its_fields_are_present(kms, case, expected_method, expected_logins):
    mock = kms["mock"]
    alice = {"username": "alice", "password": mock.USERS["alice"]["password"]}
    bob = {"username": "bob", "password": mock.USERS["bob"]["password"]}
    kwargs = {
        "userpass_with_leftover_token": {"auth_type": "userpass", **alice, "api_token": "bob-api-token-1"},
        "token_with_leftover_userpass": {"auth_type": "token", **bob, "api_token": "alice-api-token-1"},
        "userpass_named_but_only_a_token_row": {"auth_type": "userpass", "api_token": "alice-api-token-1"},
        "no_auth_type_with_userpass": dict(alice),
        "no_auth_type_with_token": {"api_token": "alice-api-token-1"},
        # Both kinds present and no auth_type: the token wins (bob's login is never used).
        "no_auth_type_with_both_kinds": {**bob, "api_token": "alice-api-token-1"},
    }[case]
    c = kc.KmsLighthouseClient(base_url=kms["base_url"], allow_http=True, **kwargs)
    assert c.auth_method == expected_method
    result = c.test_connection()
    assert result["success"] is True, result
    assert mock.STATE["login_count"] == expected_logins
    assert {row[0] for row in _rows(kms, "/cm/tree/branch/view")} == {"alice"}


def test_login_without_a_session_is_not_treated_as_logged_in(kms):
    mock = kms["mock"]
    mock.STATE["login_mode"] = "none"   # SUCCESS, but no cookie and no token
    c = client(kms)
    result = c.test_connection()
    assert result["success"] is False
    assert _no_marker(result["message"]) == []
    # Not blamed on the password: the login itself was accepted.
    assert result["message"] != str(kc.KmsHTTPError(401, "auth"))
    # Nor is it the generic "unexpected response" answer: it names what is missing.
    assert result["message"] != str(kc.KmsHTTPError(200, "server"))
    for _ in range(2):
        with pytest.raises(kc.KmsHTTPError) as info:
            c._request("tree", "/cm/tree/branch/view")
        assert (info.value.status, info.value.kind) == (200, "server")
        assert str(info.value) == result["message"]
    # Every call tried to log in again; none went out without a session.
    assert mock.STATE["accepted_logins"] == 3
    assert _rows(kms, "/cm/tree/branch/view") == []
    assert _rows(kms, "/sessionInfo") == []


def test_unexpected_failure_is_logged_by_class_name_only(kms, caplog, monkeypatch):
    marker = "unexpected-" + uuid.uuid4().hex

    def explode(self, *args, **kwargs):
        raise RuntimeError(marker)

    monkeypatch.setattr(kc.requests.Session, "request", explode)
    caplog.set_level(logging.DEBUG, logger=kc.__name__)
    result = token_client(kms).test_connection()
    assert result == {"success": False, "message": "KMS connection test failed."}
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings and "RuntimeError" in warnings[0].getMessage()
    assert all(marker not in r.getMessage() and not r.exc_info for r in caplog.records)


_KINDS = ("auth", "forbidden", "not_found", "throttled", "bad_request", "server", "no_data", "redirect",
          "rejected", "unreachable", "too_large")


def test_error_kinds_have_fixed_messages_without_auth_markers():
    for kind in _KINDS:
        err = kc.KmsHTTPError(500, kind)
        assert (err.status, err.kind) == (500, kind)
        assert str(err) and _no_marker(str(err)) == [], kind
    with pytest.raises(ValueError):
        kc.KmsHTTPError(500, "no-such-kind")
    # The sweep over every fixed string, including those only some paths use.
    fixed = [*kc._MESSAGES.values(), kc._USERPASS_AUTH, kc._TOKEN_AUTH, kc._TOP_LEVEL_HINT, kc._NO_SESSION,
             kc._HELD_AUTH, kc._SESSION_REFUSED]
    for message in fixed:
        assert _no_marker(message) == [], message


def test_top_level_rejection_hints_root_folder(kms):
    kms["mock"].STATE["top_level_requires_parent"] = True
    result = client(kms).test_connection()
    assert result["success"] is False
    assert "Root folder ID" in result["message"] and _no_marker(result["message"]) == []
    assert "empty" not in client(kms, root_folder_id=78).test_connection()["message"]


@pytest.mark.parametrize("make", [client, token_client])
@pytest.mark.parametrize("root", [95, 0, 999999], ids=["empty_folder", "zero", "unknown_folder"])
def test_a_configured_root_that_comes_back_empty_fails_the_test(kms, make, root):
    """KMS answers 200 SUCCESS with no records for a parentId that is not valid, as for an empty folder."""
    result = make(kms, root_folder_id=root).test_connection()
    assert result["success"] is False, result
    assert result["reachable"] is True, "a save is blocked only when the host is unreachable"
    assert str(root) in result["message"] and "Root folder ID" in result["message"]
    assert _no_marker(result["message"]) == []


@pytest.mark.parametrize("make", [client, token_client])
def test_a_layout_kms_refuses_fails_the_test(kms, make):
    kms["mock"].STATE["layout_status"] = 400
    result = make(kms, layout_id=7).test_connection()
    assert result["success"] is False, result
    assert result["reachable"] is True, "a save is blocked only when the host is unreachable"
    assert "Layout ID" in result["message"] and "7" in result["message"]
    assert _no_marker(result["message"]) == []


def test_a_filters_call_that_breaks_leaves_the_test_to_the_search(kms):
    kms["mock"].STATE["body_fault"] = {"route": "/search/global/filters", "fault": "truncated"}
    result = client(kms, layout_id=7).test_connection()
    assert result["success"] is True, result
    assert len(_rows(kms, "/search/global/filters")) == 1


# ------------------------------------------------------------------ P2: transport hardening
# `_request` is the transport seam the plan declares for P2-P6 (search, list and
# read arrive in P3-P5); these tests drive it against the mock's real socket.
_TREE = "/cm/tree/branch/view"


def _assert_closed(err, *secrets):
    """A KmsHTTPError with no exception chain and none of `secrets` in its text."""
    assert err.__context__ is None and err.__cause__ is None
    assert _no_marker(str(err)) == []
    for secret in secrets:
        assert secret not in str(err) and secret not in repr(err)


@pytest.mark.parametrize("expired_response,kind", [("401", "auth"), ("302", "redirect")])
def test_token_expiry_is_auth_error_without_login(kms, expired_response, kind):
    mock = kms["mock"]
    mock.STATE["expired_response"] = expired_response
    stale = "expired-token-" + uuid.uuid4().hex   # well formed, but KMS no longer knows it
    c = token_client(kms, api_token=stale)
    with pytest.raises(kc.KmsHTTPError) as info:
        c._request("tree", _TREE)
    assert info.value.kind == kind
    _assert_closed(info.value, stale)
    if kind == "auth":
        # The token wording, not the username/password one.
        assert str(info.value) != str(kc.KmsHTTPError(401, "auth"))
    assert mock.STATE["login_count"] == 0
    assert len(_rows(kms, _TREE)) == 1
    result = c.test_connection()
    assert result["success"] is False and stale not in repr(result)
    assert mock.STATE["login_count"] == 0


def test_oversized_response_is_refused(kms, caplog, monkeypatch):
    mock = kms["mock"]
    caplog.set_level(logging.DEBUG, logger=kc.__name__)
    c = token_client(kms)
    monkeypatch.setattr(kc, "_MAX_RESPONSE_BYTES", mock.OVERSIZED_BYTES // 4)
    with pytest.raises(kc.KmsHTTPError) as info:
        c._request("item", "/_mock/oversized")
    assert (info.value.status, info.value.kind) == (200, "too_large")
    _assert_closed(info.value)
    own = [r.getMessage() for r in caplog.records if r.name == kc.__name__]
    assert any("too_large" in m for m in own)
    # The same body under a cap that fits it is read in full.
    monkeypatch.setattr(kc, "_MAX_RESPONSE_BYTES", mock.OVERSIZED_BYTES * 2)
    assert len(c._request("item", "/_mock/oversized")["data"]) == mock.OVERSIZED_BYTES


def _closed_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def test_closed_errors_pass_fixed_errors_and_close_the_rest(caplog):
    caplog.set_level(logging.DEBUG, logger=kc.__name__)
    marker = "unexpected-" + uuid.uuid4().hex
    fixed = [kc.KmsError("fixed"), kc.KmsHTTPError(404, "not_found"), GlobScopeError("outside"),
             FileTooLargeError("too big"), SearchStopped("deadline", [])]
    for exc in fixed:
        @kc._closed_errors
        def fixed_failure(exc=exc):
            raise exc
        with pytest.raises(type(exc)) as info:
            fixed_failure()
        assert info.value is exc

    @kc._closed_errors
    def broken(value):
        if value:
            raise RuntimeError(marker)
        return "ok"

    assert broken(False) == "ok" and broken.__name__ == "broken"
    with pytest.raises(kc.KmsHTTPError) as info:
        broken(True)
    assert (info.value.status, info.value.kind) == (0, "server")
    _assert_closed(info.value, marker)
    # Logged by class name only.
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("broken" in w and "RuntimeError" in w for w in warnings), warnings
    assert all(marker not in r.getMessage() and not r.exc_info for r in caplog.records)


# ------------------------------------------------------------------ P2: refusals are logged by reason
_REFUSAL_MARKER = "refusal-marker-" + uuid.uuid4().hex


@pytest.mark.parametrize("case,op", [
    ("not_json", "tree"), ("error_body", "item"), ("bad_tree_shape", "tree"),
    ("unusable_login_token", "login"), ("no_session", "login"),
])
def test_refusals_are_logged_by_a_fixed_reason_only(kms, raw_kms, caplog, case, op):
    caplog.set_level(logging.DEBUG, logger=kc.__name__)
    mock = kms["mock"]
    if case == "not_json":
        raw_kms["state"]["response"] = _http_200(b"<html>" + _REFUSAL_MARKER.encode() + b"</html>")
        c = kc.KmsLighthouseClient(base_url=raw_kms["base_url"], allow_http=True, api_token="raw-api-token")
        call = lambda: c._request("tree", _TREE)  # noqa: E731
    elif case == "error_body":
        call = lambda: token_client(kms)._request("item", f"/_mock/status_error/{_REFUSAL_MARKER}")  # noqa: E731
    elif case == "bad_tree_shape":
        mock.STATE["odd_shapes"] = "bad_id"
        call = None
    elif case == "unusable_login_token":
        raw_kms["state"]["response"] = _http_200(json.dumps(
            {"status": "SUCCESS", "data": {"token": "lt " + _REFUSAL_MARKER}}).encode())
        c = kc.KmsLighthouseClient(base_url=raw_kms["base_url"], allow_http=True, username="alice",
                                   password=_SECRET_PW)
        call = lambda: c._request("tree", _TREE)  # noqa: E731
    else:
        mock.STATE["login_mode"] = "none"
        call = lambda: client(kms)._request("tree", _TREE)  # noqa: E731
    if call is None:
        result = token_client(kms).test_connection()
        assert result["success"] is False
        info_lines = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
        assert any("test_connection" in line and "server" in line for line in info_lines), info_lines
    else:
        with pytest.raises(kc.KmsHTTPError):
            call()
    own = [r.getMessage() for r in caplog.records if r.name == kc.__name__]
    assert any(line.startswith(f"kms_lighthouse {op} refused: ") for line in own), own
    for line in own:
        assert _REFUSAL_MARKER not in line and _SECRET_PW not in line and mock.ODD_MARKER not in line


# ------------------------------------------------------------------ P2b: session reuse and login hold
def _frozen_clock(monkeypatch, start=1000.0):
    """Replace the client's clock seam; returns a one-item list holding the current time."""
    now = [start]
    monkeypatch.setattr(kc, "_clock", lambda: now[0])
    return now


def test_a_password_that_is_not_valid_utf8_still_builds_a_client(kms):
    # A JSON credential can carry a lone surrogate; building the pool key must not raise with it.
    odd = "pw-\ud800-" + uuid.uuid4().hex[:8]
    with pytest.raises(kc.KmsHTTPError) as info:
        client(kms, password=odd)._request("tree", _TREE)
    _assert_closed(info.value, odd)
    # Refused here, before anything is sent: not "KMS could not be reached".
    assert (info.value.status, info.value.kind) == (0, "server")
    assert str(info.value) != str(kc.KmsHTTPError(0, "server"))
    assert kms["mock"].STATE["login_count"] == 0
    assert _rows(kms, _TREE) == []


def test_pool_is_bounded_and_keeps_a_recently_used_hold(kms, monkeypatch):
    mock = kms["mock"]
    _frozen_clock(monkeypatch)
    monkeypatch.setattr(kc, "_SESSION_POOL_MAX", 2)
    wrong = "wrong-" + uuid.uuid4().hex
    with pytest.raises(kc.KmsHTTPError):
        client(kms, password=wrong)._request("tree", _TREE)        # alice is held
    client(kms, user="bob")._request("tree", _TREE)                # bob has a live session
    with pytest.raises(kc.KmsHTTPError):
        client(kms, password=wrong)._request("tree", _TREE)        # the held entry is used again
    assert mock.STATE["login_count"] == 2
    client(kms, user="svc")._request("tree", _TREE)                # a third identity: one entry must go
    assert len(kc._POOL) == 2
    # The least recently used entry (bob) went, not the hold that was just used.
    with pytest.raises(kc.KmsHTTPError) as info:
        client(kms, password=wrong)._request("tree", _TREE)
    assert info.value.kind == "auth"
    assert mock.STATE["login_count"] == 3                          # svc's login only; alice is still held


def test_pool_does_not_evict_an_entry_with_a_login_in_flight(kms, monkeypatch):
    mock = kms["mock"]
    _frozen_clock(monkeypatch)
    monkeypatch.setattr(kc, "_SESSION_POOL_MAX", 2)
    wrong = "wrong-" + uuid.uuid4().hex
    mock.STATE["hold_login"] = True
    outcome = []

    def rejected_search():
        try:
            client(kms, password=wrong).search_files("billing")
        except kc.KmsHTTPError as exc:
            outcome.append(exc.kind)

    worker = threading.Thread(target=rejected_search)
    worker.start()
    try:
        assert mock.HELD["arrived"].wait(5)     # alice's login is parked at KMS
        client(kms, user="bob")                  # built, never logged in
        client(kms, user="svc")                  # a third identity: one entry must go
        assert len(kc._POOL) == 2
    finally:
        mock.HELD["release"].set()
        worker.join(10)
    assert outcome == ["auth"] and mock.STATE["login_count"] == 1
    mock.STATE["hold_login"] = False
    # The rejection landed on the pooled entry, so the hold covers a new instance too.
    with pytest.raises(kc.KmsHTTPError) as info:
        client(kms, password=wrong).search_files("billing")
    assert info.value.kind == "auth"
    assert mock.STATE["login_count"] == 1


# ------------------------------------------------------------------ the secret key sign-in (hash login)
def key_client(kms, email="alice@example.com", **kw):
    """A client that signs ``email`` in with the tenant's secret key (the documented hash login)."""
    kw.setdefault("secret_key", kms["mock"].SECRET_KEY)
    kw.setdefault("base_url", kms["base_url"])
    kw.setdefault("allow_http", True)
    return kc.KmsLighthouseClient(auth_type="secret_key", member_email=email, **kw)


def test_the_login_hash_is_the_one_kms_documents():
    # KMS's integration notes: HMAC-SHA256 of "email:timestamp", keyed with the secret (a GUID).
    # The expected value was computed outside this code, with `openssl dgst -sha256 -hmac`.
    assert kc.kms_login_hash("3f2504e0-4f89-11d3-9a0c-0305e82c3301", "dana@example.com", 1798400000) == (
        "5ba02f25d5599fa6d77163dbf3867617a48c453e04883dde0eac8343826f4bd3")


def test_the_person_named_is_the_person_kms_answers_for(kms):
    mock = kms["mock"]
    signed_in = key_client(kms).test_connection()
    assert signed_in["success"] is True and signed_in["details"]["auth_method"] == "secret_key", signed_in
    # The same key, two emails: each sees what their own KMS user may, on a token of their own.
    alice = {f["id"] for f in key_client(kms, root_folder_id=10).list_files()}
    bob = {f["id"] for f in key_client(kms, email="bob@example.com", root_folder_id=10).list_files()}
    assert bob and bob < alice
    assert {user for user, method, _ in mock.REQUEST_LOG if method == "GET"} == {"alice", "bob"}
    # An email KMS does not know is refused, and nobody else's session is used for it.
    mock.REQUEST_LOG.clear()
    with pytest.raises(kc.KmsHTTPError) as info:
        key_client(kms, email="stranger@example.com").list_files()
    assert info.value.kind == "auth" and str(info.value) == kc._HASH_AUTH
    assert [user for user, _, _ in mock.REQUEST_LOG] == [None]


def test_a_key_without_a_person_builds_no_client(kms):
    # Indexing and health sweeps run with no signed-in user: there is nobody to sign in as.
    with pytest.raises(kc.KmsError) as info:
        kc.KmsLighthouseClient(base_url=kms["base_url"], allow_http=True, auth_type="secret_key",
                               secret_key=kms["mock"].SECRET_KEY)
    assert str(info.value) == kc._NO_MEMBER
    assert kms["mock"].STATE["login_count"] == 0


@pytest.mark.parametrize("tenant", ["header", "url"])
def test_the_token_goes_where_the_connection_says_and_only_there(kms, tenant):
    mock = kms["mock"]
    other = "url" if tenant == "header" else "header"
    mock.STATE["token_placement"] = tenant
    listed = key_client(kms, email="bob@example.com", root_folder_id=10, token_placement=tenant).list_files()
    assert {f["id"] for f in listed if not f["is_folder"]} == {"item:301", "item:302"}
    assert key_client(kms, email="bob@example.com", token_placement=tenant).test_connection()["success"] is True
    # The other setting (another person, so no token is pooled yet): KMS takes the hash and then
    # refuses the token, and the test says what to change.
    wrong = key_client(kms, token_placement=other).test_connection()
    assert wrong["success"] is False and wrong["login_refused"] == "session_refused", wrong
    assert "Send token as" in wrong["message"]
    assert mock.SECRET_KEY not in str(wrong)


def test_the_token_is_reused_for_its_lifetime_and_no_longer(kms, monkeypatch):
    mock = kms["mock"]
    now = _frozen_clock(monkeypatch)
    hours = 3
    key_client(kms, token_ttl_hours=hours).search_files("billing")
    assert mock.STATE["login_count"] == 1
    # Well past the 10 minutes a password session is kept: still the same token.
    now[0] += hours * 3600 - 5
    key_client(kms, token_ttl_hours=hours).search_files("billing")
    assert mock.STATE["login_count"] == 1
    now[0] += 10
    key_client(kms, token_ttl_hours=hours).search_files("billing")
    assert mock.STATE["login_count"] == 2
    # A token KMS drops early costs one new login, not an error.
    mock.expire_sessions()
    assert key_client(kms, token_ttl_hours=hours).search_files("billing")
    assert mock.STATE["login_count"] == 3


def test_every_hash_login_sends_a_hash_kms_has_not_seen(kms, monkeypatch):
    mock = kms["mock"]
    # Several logins inside one clock second: KMS takes a hash once, so each must differ.
    monkeypatch.setattr(kc, "_wall_clock", lambda: 1_800_000_000.4)
    monkeypatch.setitem(mock.STATE, "hash_max_age", 10**10)
    for _ in range(3):
        assert key_client(kms).test_connection()["success"] is True     # a test always logs in fresh
    stamps = [entry["timestamp"] for entry in mock.STATE["hash_logins"]]
    assert len(set(stamps)) == 3 and all(entry["accepted"] for entry in mock.STATE["hash_logins"])


def test_a_refused_hash_login_is_not_repeated_and_leaks_nothing(kms, caplog):
    mock = kms["mock"]
    secret = "wrong-key-" + uuid.uuid4().hex
    caplog.set_level(logging.DEBUG)
    first = key_client(kms, secret_key=secret).test_connection()
    again = key_client(kms, secret_key=secret).test_connection()
    assert first["login_refused"] == "rejected" and again["login_refused"] == "held", (first, again)
    assert mock.STATE["login_count"] == 1, "a refused sign-in is not sent again for a while"
    # The right key is another identity: it is not held back by the wrong one.
    assert key_client(kms).test_connection()["success"] is True
    logged = " ".join(record.getMessage() for record in caplog.records)
    for hidden in (secret, mock.SECRET_KEY, "hash=", "token="):
        assert hidden not in logged and hidden not in str(first) + str(again)


def test_a_refused_email_is_told_apart_from_everything_that_must_block_a_save(kms):
    """``connectivity`` + ``member_refused``: KMS answered its login and refused this one email."""
    mock = kms["mock"]
    refused = key_client(kms, email="stranger@example.com").test_connection()
    assert refused["success"] is False and refused["connectivity"] is True and refused["member_refused"] is True
    held = key_client(kms, email="stranger@example.com").test_connection()
    assert held["login_refused"] == "held" and held["connectivity"] is True and held["member_refused"] is True

    def blocked(result):
        return result["success"] is False and "connectivity" not in result and "member_refused" not in result

    # The login worked and the token was refused: a setting is wrong, for everyone.
    mock.STATE["token_placement"] = "url"
    assert blocked(key_client(kms).test_connection())
    mock.STATE["token_placement"] = "header"
    # Not KMS at this address, or nothing there at all.
    assert blocked(key_client(kms, email="x@example.com", api_prefix="/not/kms").test_connection())
    assert blocked(key_client(kms, email="y@example.com", base_url="http://127.0.0.1:9").test_connection())
    # A shared login that KMS refuses is a wrong password, never a savable state.
    assert blocked(client(kms, password="wrong-" + uuid.uuid4().hex).test_connection())


def test_only_the_secret_key_sign_in_keeps_a_file_list(kms):
    listed = key_client(kms, email="bob@example.com", root_folder_id=10, index_mode="metadata").get_schemas()
    live = {f["id"] for f in key_client(kms, email="bob@example.com", root_folder_id=10).list_files()
            if not f["is_folder"]}
    # One row per article or scenario this person sees: titles and folders, never content.
    assert {t.metadata_json["kms_lighthouse"]["file_id"] for t in listed} == live
    assert len({t.name for t in listed}) == len(listed)
    assert all(set(t.metadata_json["kms_lighthouse"]) >= {"file_id", "modified_at", "kind"} for t in listed)
    # Live only unless asked, and never for a shared login: that list would be one account's view.
    assert key_client(kms, email="bob@example.com").get_schemas() == []
    assert client(kms, index_mode="metadata").get_schemas() == []
    assert token_client(kms, index_mode="metadata").get_schemas() == []
    # The cap bounds the walk.
    assert len(key_client(kms, index_mode="metadata", max_catalog_objects=3).get_schemas()) == 3
