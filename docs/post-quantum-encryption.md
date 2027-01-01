# Post-quantum encryption

What protects a deployment against an attacker who records traffic or steals a
database today and gets a quantum computer later, and what an operator has to
do about it. Short version: keep the reverse proxy and the image current, and
nothing else is required.

| Layer | Protection | Default | Operator action |
|---|---|---|---|
| Browser → app (inbound TLS) | Hybrid key exchange `X25519MLKEM768` | On with the shipped Caddy (2.10+) | Kubernetes: check your ingress controller (below) |
| App → LLM providers, data sources, identity providers (outbound TLS) | Hybrid key exchange `X25519MLKEM768`, classical fallback | On (needs OpenSSL 3.5+, which the Docker image has) | None. Optional: refuse classical |
| Stored credentials and payloads | AES-256-GCM | On for new writes | None. Optional: rollback format, key rotation |

Signatures are out of scope here: sessions and links are HMAC-SHA256 (not
affected), and the RSA signatures used with third parties (Salesforce, Workday,
Snowflake key-pair, SAML, OIDC) are chosen by those services.

## Outbound TLS

The backend's TLS clients offer `X25519MLKEM768` first and fall back to a
classical group for servers that do not support it. This comes from OpenSSL
3.5+, linked by the Python in the Docker image; the image build fails if that
ever stops being true. At startup the backend logs one line:

```
tls.pq_key_exchange: available (OpenSSL 3.5.x offers X25519MLKEM768 first, with classical fallback)
```

A `WARNING ... unavailable` line instead means the interpreter links an older
OpenSSL (a custom image or a bare-metal install): outbound TLS still works, on
classical key exchange only.

### Which of my hosts support it?

```bash
cd backend && python -m app.core.tls_pq_probe api.anthropic.com my-warehouse.internal:443
```

```
hybrid      api.anthropic.com:443
classical   my-warehouse.internal:443
```

`hybrid` means the host completed a handshake with only `X25519MLKEM768` on
offer; `classical` means it speaks TLS but refused that group; `unreachable`
means no TLS handshake happened. The probe connects directly (it ignores
`HTTPS_PROXY`), does not verify certificates and sends no data. The exit code
is 0 only when every host is `hybrid`.

### Refusing classical key exchange (optional)

There is no in-app switch, because Python 3.13 cannot select key-exchange
groups from code. Use OpenSSL's own configuration instead: start the backend
with

```
OPENSSL_CONF=/app/backend/configs/openssl-pq-required.cnf
```

Every TLS connection the process opens then needs a server that supports
`X25519MLKEM768`; anything else fails its handshake. Probe every host first.
Libraries that bundle their own, older OpenSSL (some database drivers) read
the same file, reject the group name and stop connecting, so test the
deployment's own connections before relying on this.

## Inbound TLS

`docker-compose.yaml` runs Caddy 2.10, which negotiates `X25519MLKEM768` with
browsers that offer it (current Chrome, Edge and Firefox do). Do not pin
`curves` to classical groups in the `Caddyfile`.

With the Helm chart, TLS ends at your ingress controller or load balancer, so
it depends on that component's TLS library. Check it from any machine with the
backend's Python:

```bash
python -m app.core.tls_pq_probe bow.example.com
```

## Data at rest

Everything encrypted with `encryption_key` (`BOW_ENCRYPTION_KEY`) goes through
one cipher, `backend/app/core/crypto.py`.

- **New writes** are AES-256-GCM tokens (`bw2.<key id>.<data>`). The 256-bit
  key is derived from the existing key, so there is no new secret to manage.
- **Existing rows** (Fernet, AES-128) keep working and are never rewritten in
  bulk; a row moves to the new format the next time it is saved.

### Downgrades

A release that predates this cipher cannot read `bw2.` tokens. If you may need
to roll back to one, keep writing the old format until you are sure:

```yaml
security:
  encryption_at_rest_format: fernet   # or BOW_ENCRYPTION_AT_REST_FORMAT=fernet
```

Both formats are always read, so the setting can be changed at any time.

### Rotating the encryption key

1. Generate a new key:
   `python -c "import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`
2. Set it as `BOW_ENCRYPTION_KEY` and move the old key to
   `BOW_ENCRYPTION_KEYS_PREVIOUS` (comma separated, newest first; or
   `encryption_keys_previous` in `bow-config.yaml`).
3. Restart.

Previous keys only decrypt. New writes use the new key; rows written under an
old key keep working as long as that key stays listed. There is no bulk
re-encryption command yet, so keep old keys listed until one exists or every
credential has been saved again.

Rotation covers what is *encrypted* with the key. Values *derived* from it
change with it: every user is signed out, outstanding signed links (file
downloads, broadcast unsubscribe links, in-flight OAuth sign-ins) stop working,
and PII placeholder tokens in existing chats no longer match new ones.
