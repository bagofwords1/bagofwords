# Starburst / Trino: Kerberos authentication

BOW signs in to a Starburst Enterprise or Trino coordinator that authenticates
with Kerberos (`http-server.authentication.type=KERBEROS`). Starburst Galaxy has
no Kerberos; use a password or token there.

Three methods, on both the **Starburst** and **Trino** connectors:

| Authentication method | Who can use it | Identity Starburst sees | What the BOW server needs |
|---|---|---|---|
| **Kerberos (principal and password)** | the connection (shared) and each member (per user) | the typed principal | `krb5.conf` |
| **Kerberos (service keytab)** | the connection (shared) | BOW's service account | `krb5.conf` + keytab |
| **Kerberos SSO (per-user delegation)** | each member, automatically | the signed-in member's own AD identity | `krb5.conf` + keytab + delegation rights in AD + LDAP sign-in to BOW |

All three present the ticket the same way: SPNEGO on every request, over HTTPS.
The coordinator derives the session user from the Kerberos principal through its
own user mapping; BOW names no session user, so the two cannot disagree.

The Kerberos methods need the image's Kerberos extra (`gssapi`,
`requests-gssapi`, MIT krb5), which the default Dockerfile installs.

---

## What every method needs

### On the BOW server

A `krb5.conf` for the realm, mounted at `/etc/krb5.conf`:

```ini
[libdefaults]
    default_realm = CORP.EXAMPLE.COM
    dns_lookup_kdc = true
    forwardable = true        # required for delegation; harmless otherwise

[domain_realm]
    .corp.example.com = CORP.EXAMPLE.COM
    corp.example.com = CORP.EXAMPLE.COM
```

The KDC must be reachable from the BOW server (TCP/UDP 88) and the clocks must
agree to within five minutes.

### On the connection

- **Protocol** `https`. Kerberos is refused over plain HTTP.
- **Host** must be the name the coordinator's service principal is registered
  for. With the default service name that principal is `HTTP/<host>@REALM`.
  If you connect through an alias or a load balancer, enter the registered name
  under **Kerberos hostname override**.
- **Kerberos service name**: leave blank for `HTTP`. Set it only if the
  coordinator uses another
  (`http-server.authentication.krb5.service-name`).
- If the coordinator's certificate comes from an internal CA, paste the CA
  under **CA certificate (PEM)**. This is used even when the deployment sets
  `REQUESTS_CA_BUNDLE`.

Check the pieces from inside the BOW container before touching the app:

```bash
kinit alice@CORP.EXAMPLE.COM          # realm and KDC reachable, password accepted
kvno HTTP/coordinator.corp.example.com   # the coordinator's principal exists
```

---

## Kerberos (principal and password)

BOW signs in to the realm with a principal and password and presents the
ticket. Nothing has to be set up in Active Directory and no keytab is needed.

**Shared account.** Choose the method on the connection and enter one principal
(`svc-reporting@CORP.EXAMPLE.COM`) and its password. Every query runs as that
account.

**Each member's own login.** Also turn on **Require user authentication**. Each
member then opens the connection, chooses *Kerberos (principal and password)*
and saves their own. Their queries run as them: Starburst applies their grants
and its query history shows their name. The account saved on the connection is
used only for indexing the catalog.

What to tell members:

- The password is stored encrypted, like any other saved credential.
- **When the domain password changes, enter the new one in BOW.** Until then
  their queries, including scheduled reports, fail with *"Kerberos refused the
  sign-in … the password is incorrect"*.
- Accounts that can only sign in with a smart card or MFA cannot use this
  method. Use delegation for them.

### Account lockout

A wrong or rotated password must not be retried on every query: each attempt is
a failed logon, and a scheduled report would lock the account. BOW therefore
remembers a refusal and does not contact the KDC again with the same password:

| The KDC said | Remembered for |
|---|---|
| password incorrect, password expired | 60 minutes |
| account locked or disabled, account expired | 5 minutes |
| principal unknown | 1 minute |

So one wrong password costs the account one failed logon per BOW worker process
per hour. Entering a different password is tried immediately. A KDC that cannot
be reached is not remembered.

---

## Kerberos (service keytab)

Every query runs as BOW's own service account. Same setup as
[SQL Server](sql-server-kerberos.md#phase-a--service-account-kerberos-keytab):
create a domain service account with AES keys, export a keytab, and mount it.

```yaml
services:
  bagofwords:
    volumes:
      - ./krb5.conf:/etc/krb5.conf:ro
      - ./svc-bow.keytab:/etc/bagofwords/svc-bow.keytab:ro
    environment:
      KRB5_CLIENT_KTNAME: /etc/bagofwords/svc-bow.keytab
```

Leave **Service principal** blank to use the keytab's default identity; set it
when the keytab holds several.

---

## Kerberos SSO (per-user delegation)

Queries run as the signed-in member's own AD identity. No password is stored
for anyone: BOW's service account obtains a ticket on the member's behalf
(S4U2Self, then S4U2Proxy to the coordinator).

This is the same mechanism, ticket manager and identity checks as
[SQL Server's](sql-server-kerberos.md#phase-b--per-user-sso-via-kerberos-constrained-delegation).
In short:

1. Members sign in to BOW through LDAP / Active Directory. Delegation is only
   ever performed for a directory identity BOW verified at sign-in and
   re-verifies on use; it is never taken from an email address or from
   anything a member typed.
2. The service account has its own SPN and is trusted for constrained
   delegation with protocol transition ("Use any authentication protocol") to
   the **coordinator's** principal, `HTTP/<coordinator-fqdn>`.
3. `forwardable = true` in `krb5.conf`.
4. On the connection: choose **Kerberos (service keytab)** and turn on
   **Require user authentication**.

Members then need to do nothing. A member delegation cannot cover (no directory
sign-in, an account marked "sensitive and cannot be delegated", Protected
Users) can instead save their own principal and password on the connection; a
saved login takes precedence over delegation for that member.

After connecting, BOW checks that the coordinator reports the user the
delegated ticket is for (`SELECT current_user`), accepting the principal with
or without its realm, case-insensitively. A coordinator whose user mapping
rewrites names beyond that is refused under delegation; use the typed method
there.

Smoke test for the whole AD chain, from the container:

```bash
kinit -kt /etc/bagofwords/svc-bow.keytab svc-bow@CORP.EXAMPLE.COM
kvno -U jdoe@corp.example.com -P HTTP/coordinator.corp.example.com
```

---

## Verifying on the Starburst side

```sql
SELECT current_user;
```

and the coordinator's query history (`system.runtime.queries`, or the Starburst
UI) show the identity per query. Queries from BOW carry the source `bagofwords`.

## Troubleshooting

| Message | Cause |
|---|---|
| `Kerberos could not get a ticket for the coordinator (HTTP/<host>): … Server not found in Kerberos database` | Host is not the name the coordinator's principal is registered for. Use the FQDN, or set **Kerberos hostname override**; check the service name |
| `error 401` after a ticket was obtained | The coordinator's principal uses another service name, or its keytab does not match the principal the ticket was issued for |
| `Kerberos refused the sign-in for …: the password is incorrect` | Wrong or changed password. Enter the current one; a different password is tried at once |
| `… the account is locked or disabled` | Unlock the account in AD. BOW tries again within five minutes |
| `Could not get a Kerberos ticket for …: Cannot contact any KDC` | `krb5.conf` realm / KDC, DNS, or the network path to the KDC |
| `Clock skew too great` | NTP on the BOW host |
| `Kerberos support requires the 'gssapi' … packages` | The image was built without the Kerberos extra |
| `Kerberos SSO requires a verified directory identity` | The member did not sign in through LDAP; they can save a principal and password instead |
| `S4U2Self impersonation of … failed` / `KDC can't fulfill requested option` | The service account is not trusted to delegate to the coordinator's principal, delegation is "Kerberos only", or the member's account cannot be delegated |
| `Starburst authenticated identity mismatch` | Under delegation, the coordinator's user mapping produced a name that is neither the principal nor the principal without its realm |
| `Access Denied: User … cannot impersonate user …` | Not produced by BOW's Kerberos methods (no session user is named). Seen with a password or token login whose **User** differs from the authenticated identity |
