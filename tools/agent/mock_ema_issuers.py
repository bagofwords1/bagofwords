#!/usr/bin/env python3
"""Local stand-ins for the two Enterprise-Managed Authorization issuers.

Simulates a customer who signs in to Bag of Words with Okta and uses Claude,
so BOW's ID-JAG grant can be driven end to end without real tenants:

- **Okta** (``/okta``): a minimal OIDC provider for BOW's own SSO sign-in
  (authorize auto-approves the user named by ``login_hint`` or ``--okta-user``,
  token returns a signed ID token) plus Cross App Access: an RFC 8693 token
  exchange at the same token endpoint that turns a user's ID token into an
  ID-JAG (``typ: oauth-id-jag+jwt``) for a resource authorization server.
- **Claude** (``/issuers/<id>``): a per-organization Claude issuer publishing
  ``.well-known/openid-configuration`` and keys. ``POST /sim/claude/sign`` mints
  the assertion Claude would sign for one of its members (simulation only).

Keys and Okta user ids are generated on first start; pass ``--state FILE`` to
keep them across restarts (a real IdP's keys and user ids don't change). Run it
with the backend's interpreter:

    backend/.venv/bin/python tools/agent/mock_ema_issuers.py --port 9100 --state /tmp/ema.json

BOW needs an ``oidc_providers`` entry with ``issuer: http://localhost:9100/okta``
(client id/secret below) and, for the Claude issuer, the backend started with
``BOW_ID_JAG_CLAUDE_ISSUER_PREFIX=http://localhost:9100/issuers/``.
"""

import argparse
import hashlib
import json
import secrets
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

OKTA_CLIENT_ID = "0oa-bow-sso"
OKTA_CLIENT_SECRET = "okta-sim-secret"
CLAUDE_CLIENT_ID = "0oa-claude"  # Claude's own registration at Okta
ID_JAG_TYPE = "urn:ietf:params:oauth:token-type:id-jag"
ID_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:id_token"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"


def _jwk(public_key, kid, alg):
    algo = jwt.algorithms.RSAAlgorithm if alg == "RS256" else jwt.algorithms.ECAlgorithm
    value = json.loads(algo.to_jwk(public_key))
    value.update({"kid": kid, "alg": alg, "use": "sig"})
    return value


class State:
    def __init__(self, base, claude_issuer_id, state_path=None):
        self.base = base
        self.okta_issuer = f"{base}/okta"
        self.claude_issuer = f"{base}/issuers/{claude_issuer_id}"
        self.state_path = state_path
        self.codes = {}
        saved = {}
        if state_path:
            try:
                with open(state_path) as fh:
                    saved = json.load(fh)
            except FileNotFoundError:
                pass
        load = lambda pem: serialization.load_pem_private_key(pem.encode(), None)  # noqa: E731
        self.okta_key = load(saved["okta_key"]) if saved else rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.claude_key = load(saved["claude_key"]) if saved else ec.generate_private_key(ec.SECP256R1())  # Claude: ES256
        self.okta_users = saved.get("okta_users", {})  # email -> okta user id
        self._save()

    def _save(self):
        if not self.state_path:
            return
        pem = lambda k: k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,  # noqa: E731
                                        serialization.NoEncryption()).decode()
        with open(self.state_path, "w") as fh:
            json.dump({"okta_key": pem(self.okta_key), "claude_key": pem(self.claude_key),
                       "okta_users": self.okta_users}, fh)

    def okta_jwks(self):
        return {"keys": [_jwk(self.okta_key.public_key(), "okta-1", "RS256")]}

    def claude_jwks(self):
        return {"keys": [_jwk(self.claude_key.public_key(), "claude-1", "ES256")]}

    def okta_user(self, email):
        email = email.lower()
        if email not in self.okta_users:
            self.okta_users[email] = "00u" + secrets.token_hex(8)
            self._save()
        return self.okta_users[email]

    def id_token(self, email, aud, nonce=None):
        now = int(time.time())
        claims = {
            "iss": self.okta_issuer, "sub": self.okta_user(email), "aud": aud,
            "email": email, "email_verified": True, "name": email.split("@")[0].title(),
            "iat": now, "exp": now + 3600,
        }
        if nonce:
            claims["nonce"] = nonce
        return jwt.encode(claims, self.okta_key, "RS256", headers={"kid": "okta-1"})

    def okta_id_jag(self, id_token, audience, resource, client_id, scope):
        claims = jwt.decode(id_token, self.okta_key.public_key(), algorithms=["RS256"],
                            audience=CLAUDE_CLIENT_ID, issuer=self.okta_issuer)
        now = int(time.time())
        body = {
            "iss": self.okta_issuer, "sub": claims["sub"], "email": claims["email"],
            "aud": audience, "client_id": client_id, "jti": str(uuid.uuid4()),
            "iat": now, "exp": now + 300,
        }
        if resource:
            body["resource"] = resource
        if scope:
            body["scope"] = scope
        return jwt.encode(body, self.okta_key, "RS256",
                          headers={"kid": "okta-1", "typ": "oauth-id-jag+jwt"})

    def claude_id_jag(self, email, audience, resource, client_id, scope="", overrides=None):
        now = int(time.time())
        body = {
            "iss": self.claude_issuer,
            "sub": hashlib.sha256(email.lower().encode()).hexdigest()[:26],
            "email": email, "aud": [audience], "client_id": client_id,
            "resource": resource, "jti": secrets.token_urlsafe(18),
            "iat": now, "exp": now + 45,
        }
        if scope:
            body["scope"] = scope
        body.update(overrides or {})
        return jwt.encode(body, self.claude_key, "ES256",
                          headers={"kid": "claude-1", "typ": "oauth-id-jag+jwt"})


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print("[mock-ema]", self.command, self.path.split("?")[0], fmt % args, flush=True)

        def _send(self, status, body, headers=None):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _form(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            if self.headers.get("Content-Type", "").startswith("application/json"):
                return json.loads(raw or "{}")
            return {k: v[0] for k, v in parse_qs(raw).items()}

        def do_GET(self):
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            o = state.okta_issuer
            if url.path == "/okta/.well-known/openid-configuration":
                return self._send(200, {
                    "issuer": o, "authorization_endpoint": f"{o}/v1/authorize",
                    "token_endpoint": f"{o}/v1/token", "userinfo_endpoint": f"{o}/v1/userinfo",
                    "jwks_uri": f"{o}/v1/keys", "response_types_supported": ["code"],
                    "id_token_signing_alg_values_supported": ["RS256"],
                    "grant_types_supported": ["authorization_code", EXCHANGE],
                })
            if url.path == "/okta/v1/keys":
                return self._send(200, state.okta_jwks())
            if url.path == "/okta/v1/authorize":
                email = (q.get("login_hint") or state.default_user).lower()
                code = secrets.token_urlsafe(16)
                state.codes[code] = {"email": email, "nonce": q.get("nonce"), "client_id": q.get("client_id")}
                target = f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q.get('state', '')})}"
                self.send_response(302)
                self.send_header("Location", target)
                self.end_headers()
                return
            if url.path == "/okta/v1/userinfo":
                token = (self.headers.get("Authorization") or "")[7:]
                email = state.codes.get(f"at:{token}")
                if not email:
                    return self._send(401, {"error": "invalid_token"})
                return self._send(200, {"sub": state.okta_user(email), "email": email,
                                        "email_verified": True, "name": email.split("@")[0].title()})
            if url.path == f"{urlsplit(state.claude_issuer).path}/.well-known/openid-configuration":
                return self._send(200, {"issuer": state.claude_issuer,
                                        "jwks_uri": f"{state.claude_issuer}/jwks"})
            if url.path == f"{urlsplit(state.claude_issuer).path}/jwks":
                return self._send(200, state.claude_jwks())
            return self._send(404, {"error": "not_found"})

        def do_POST(self):
            url = urlsplit(self.path)
            form = self._form()
            if url.path == "/okta/v1/token":
                grant = form.get("grant_type")
                if grant == "authorization_code":
                    entry = state.codes.pop(form.get("code"), None)
                    if not entry:
                        return self._send(400, {"error": "invalid_grant"})
                    access = secrets.token_urlsafe(24)
                    state.codes[f"at:{access}"] = entry["email"]
                    return self._send(200, {
                        "access_token": access, "token_type": "Bearer", "expires_in": 3600,
                        "id_token": state.id_token(entry["email"], entry["client_id"] or OKTA_CLIENT_ID, entry["nonce"]),
                    })
                if grant == EXCHANGE and form.get("requested_token_type") == ID_JAG_TYPE:
                    # Cross App Access: Claude (client 0oa-claude) asks Okta for an
                    # ID-JAG for the user behind its ID token. ``client_id`` names
                    # Claude's client at the resource AS (BOW), as admins map it.
                    if form.get("subject_token_type") != ID_TOKEN_TYPE:
                        return self._send(400, {"error": "invalid_request"})
                    try:
                        assertion = state.okta_id_jag(
                            form["subject_token"], form["audience"], form.get("resource"),
                            form["resource_client_id"], form.get("scope"))
                    except (KeyError, jwt.PyJWTError) as exc:
                        return self._send(400, {"error": "invalid_grant", "error_description": str(exc)})
                    return self._send(200, {"access_token": assertion, "issued_token_type": ID_JAG_TYPE,
                                            "token_type": "N_A", "expires_in": 300})
                return self._send(400, {"error": "unsupported_grant_type"})
            if url.path == "/sim/okta/login":
                # Claude's own Okta sign-in for a user: an ID token for Claude's client.
                return self._send(200, {"id_token": state.id_token(form["email"], CLAUDE_CLIENT_ID)})
            if url.path == "/sim/claude/sign":
                overrides = form.get("overrides") or {}
                return self._send(200, {"assertion": state.claude_id_jag(
                    form["email"], form["audience"], form["resource"], form["client_id"],
                    form.get("scope", ""), overrides)})
            if url.path == "/sim/okta/sign":
                # Sign arbitrary ID-JAG claims with Okta's key (negative tests).
                claims = form["claims"]
                headers = {"kid": "okta-1", "typ": form.get("typ", "oauth-id-jag+jwt")}
                return self._send(200, {"assertion": jwt.encode(claims, state.okta_key, "RS256", headers=headers)})
            return self._send(404, {"error": "not_found"})

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--okta-user", default="analyst@acme.example.com")
    parser.add_argument("--claude-issuer-id", default="iss_acme_claude_org")
    parser.add_argument("--state", help="file that keeps keys and Okta user ids across restarts")
    args = parser.parse_args()
    state = State(f"http://localhost:{args.port}", args.claude_issuer_id, args.state)
    state.default_user = args.okta_user
    print(f"[mock-ema] okta issuer   {state.okta_issuer}", flush=True)
    print(f"[mock-ema] claude issuer {state.claude_issuer}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state)).serve_forever()


if __name__ == "__main__":
    main()
