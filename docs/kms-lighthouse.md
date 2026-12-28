# KMS Lighthouse

`kms_lighthouse` is a read-only knowledge connector over the **KMS Lighthouse
public API**. An agent uses it to search, browse and read KMS knowledge
**articles** (items) and decision-tree **scenarios** through the existing file
tools (`search_files`, `list_files`, `read_file`), the same way the Documentum
connector works. It needs an enterprise license and is marked beta.

There is no catalog and no index: every search, listing and read is a live call
made as one KMS identity, so KMS permissions decide what each person sees.

The connector was built and tested against a mock of the public API PDF. No real
tenant has been contacted; see [Verification boundary](#verification-boundary).

## Setup

Create a connection of type **KMS Lighthouse** and fill in:

| Field (form title) | Config key | Default | Notes |
|---|---|---|---|
| KMS Lighthouse URL | `base_url` | required | The tenant URL, for example `https://kms.example.com`. HTTPS only, unless Allow HTTP is on. It may end with the API prefix (`https://kms.example.com/kms/lh/api`), which is stripped; any other path, a user name or password in the URL, a query or a fragment is refused. |
| API path prefix | `api_prefix` | `/kms/lh/api` | One prefix for every endpoint. Change it only if your tenant serves the API elsewhere. It must be a plain path (no `.` or `..` segment). |
| Layout ID | `layout_id` | blank | Optional. When set, search sends it as `layoutId`, so search is limited to that layout. Browsing and reads ignore it. |
| Root folder ID | `root_folder_id` | blank | Optional. The KMS folder that browsing starts from. It limits **browsing only** (see [Scope](#scope)). Folder id 0 is a valid value. |
| Include offline content | `include_offline` | off | Also show content that is not Online (drafts, offline). |
| Max results | `max_results` | 200 | 1 to 1000. Upper bound on articles and scenarios returned by one search or one listing. Folders do not count. |
| Allow HTTP (test labs only) | `allow_http` | off | Allows plain HTTP for an isolated lab. Use HTTPS with a trusted certificate for customer deployments. |
| Gateway headers (under Advanced settings) | `gateway_headers` | none | Fixed HTTP headers sent on every request, for a tenant that is reached through an API gateway. See [Behind an API gateway](#behind-an-api-gateway). |

`index_mode` is `none` (live only) for every variant but the secret key, whose
form shows it together with where the token is sent, the token lifetime and when
each person's file list is built. The base URL goes
through the platform egress check like every other connector's destination.

**The account.** Ask the KMS administrator for a KMS account that may use the
KMS public API. For a shared (system) connection this is usually a dedicated
service account whose KMS permissions cover the content the agents should see.
Accounts that sign in to KMS only through single sign-on may have no KMS
password; such a person needs the token variant or a separate API account. KMS
also has an "API users" area with a secret key: with it the connection needs no
account at all, because it signs every member in by their email (see
[Secret key sign-in](#secret-key-sign-in)).

**Test connection.** For a username and password, the test always logs in fresh
(it never reuses a pooled session), then reads the session identity (optional)
and the first level of the folder tree (the root folder, or the top level). On
success the connection dialog shows the platform's "Connected successfully.
Found N documents." N counts the articles and scenarios (not folders) of one
recursive listing from the root folder or the top level. That listing stops at
200 articles and scenarios (folders do not count; Max results when that is
lower) or after 40 folder calls, whichever comes first; when it is cut, N is a
floor, even well below 200. When no root folder is set
and the top level comes back empty or is refused, the test fails with a hint to
set Root folder ID or check the account's KMS permissions. With a root folder
set, an empty answer fails the test too: KMS answers `SUCCESS` with no records
for a `parentId` that is not valid, so an empty folder and a wrong id look the
same. The connection can still be saved, so you can fix the id. A saved system
connection that keeps failing the test goes inactive after 3 status sweeps, which
also removes its search; one successful test reactivates it.

When Layout ID is set, the test also calls
`GET /search/global/filters?layoutId=`. A 400, the API doc's answer to a layout
that is not valid, fails the test with a message naming the layout. The
connection can still be saved, and the same 3-sweep rule applies. Any other failure of that call is ignored,
because the search itself is what matters. It is one call with no re-login, so
the status sweep, which re-tests system connections every 300 s, makes one call
more per test when a layout is set.

**Indexing.** The registry declares `catalog_ownership="none"`, so a new KMS
connection skips the indexing step and the file count shown for it is always 0.
The secret key variant is the exception: its catalog is per person (see
[Each person's file list](#each-persons-file-list)).

## Behind an API gateway

Some tenants are reachable only through an API gateway that wants a header of
its own on every request (an API key, a subscription key, a routing tag), on
top of the KMS sign-in. Set the KMS Lighthouse URL to the gateway address, set
the API path prefix to the path the gateway serves the KMS API under, and add
the headers under **Advanced settings → Gateway headers**.

- The headers are sent on every request of the connection: the login, the
  test, every search, listing and read, and the on-site diagnostics.
- They belong to the connection, not to a person. On a per-user connection each
  member still signs in with their own KMS login or token, and the same gateway
  headers go with their requests.
- **Values are secrets.** They are stored encrypted, and the API returns the
  header names only. The edit form shows each saved header with an empty value
  box: leave it empty to keep the saved value, type to replace it, or remove
  the row to delete the header. Test connection follows the same rule, so an
  unsaved change can be tested first.
- `Authorization` and `Cookie` carry the KMS sign-in and cannot be gateway
  headers, nor can `Host`, `Content-Length`, `Transfer-Encoding` or
  `Connection`. A gateway that wants its own token in `Authorization` has to
  take it in another header. A connection has at most 20 headers; a value is
  plain printable text of up to 4096 characters.
- A gateway usually refuses a request with 401 or 403, the statuses KMS uses
  for a wrong login or token, so the two cannot be told apart. On a connection
  with gateway headers a refused sign-in therefore also says to check the
  header names and values. A connection that needs headers and has none gets
  the plain sign-in message.

## Authentication

Three variants. The token and the username/password are available for system
and per-user connections; the secret key makes the connection per-user by itself
(see [Secret key sign-in](#secret-key-sign-in)):

| Variant | Fields | What the connector does |
|---|---|---|
| API token (Bearer) (`token`, default, recommended) | `api_token` | The pasted token is sent as `Authorization: Bearer` on every call. It never logs in and cannot be renewed: a 401 means the token is wrong or no longer valid. The token may contain only visible ASCII characters (letters, digits, punctuation, no spaces); surrounding blanks are trimmed. |
| Username / Password (`userpass`) | `username`, `password` | `POST {prefix}/login` with the username and password as query parameters (a call found outside the PDF). The session is whatever the answer carries: its cookies and, when the body holds one, a token sent as `Authorization: Bearer`. The username is trimmed; the password is used exactly as typed. |

**Use the API token when you can.** The username and password login relies on
an undocumented KMS call that sends the password in the URL, so KMS, a web
application firewall or a TLS-inspecting proxy can write it to a log. BOW never
logs it, but it cannot stop those systems from doing so. The documented
alternative is the hash login of the secret key variant.

### Secret key sign-in

The `secret_key` variant is the login the KMS Public API document describes:
`POST {prefix}/freshdesk/login?timezone=0&hash=...&email=...&timestamp=...`,
which answers with `data.token` for the KMS user with that email. The connection
holds one secret key (from the KMS "API users" area) for the whole organization,
and BOW signs each person in with it, by the email they log in to BOW with.

- **Per-user by construction.** There is no shared account, so the connection is
  saved as `user_required` with the single user mode `member_email`, whatever the
  form or API call sent. The "Require user authentication" toggle is not shown.
  Changing the connection to a token or a username and password drops that mode.
- **Nobody signs in.** A member has nothing to connect and stores nothing. Every
  call runs as the person who makes it; an organization admin reads as
  themselves too. There is no fallback to another identity.
- **Which email.** The BOW login email, which a member cannot change themselves
  (an administrator can), and only when it is verified. An unverified email is
  refused before any call to KMS. The email must be the one KMS knows the user by.
- **A member KMS does not know** reads nothing. KMS answers a refused hash with a
  bare 400, so the message names both causes: no KMS user with that email, or a
  wrong secret key. The refusal is remembered for 15
  minutes on a status-only row (no secret); **Check access** in the connection's
  detail dialog retries at once.
- **The hash.** HMAC-SHA256 of the string `email:timestamp`, keyed with the
  secret key (a GUID), sent as lower-case hex; the timestamp is Unix seconds as
  text. This is the formula in KMS's integration notes (the Public API document
  does not state it). It has not been run against a real tenant yet.
- **Send token as** (`token_placement`). Where the token KMS issues goes on later
  calls: the `Authorization: Bearer` header (the default, as in the Public API
  document) or a `token` URL parameter (as in KMS's integration notes). A tenant
  accepts one. With the wrong one, Test connection reports that KMS accepted the
  login but refused its session, and says to change this setting. In the URL the
  token can be logged by KMS, a firewall or a proxy; BOW never logs it.
- **One hash per login.** Every login builds a new hash from a new timestamp (one
  second later when the same second was already used), so a hash is never sent
  twice.
- **Token lifetime** (`token_ttl_hours`, default 24, 1 to 720). A person's token
  is reused for that long, then BOW logs in again for them. A token KMS refuses
  sooner costs one new login and one retry. Tokens live in the process's session
  pool only (see [Sessions and the login hold](#sessions-and-the-login-hold)):
  nothing is persisted, so each worker process logs a person in once.
- **Test connection** runs as the admin who presses it, with one login. It proves
  the key and the token setting for that one email, not that other members exist in KMS.
- **Test as (optional).** An admin who has no KMS user can type the email of
  someone who has one. That one test signs in as that email, which proves the
  secret key. The email travels with the test request only: it is not saved on
  the connection, and members are never signed in as it. Only people who can
  create or manage the connection can use it.
- **Sign in and Sign out.** A member is signed in from the start, with no
  form. **Sign out** records their choice (nothing else is stored for them),
  drops their KMS token and their own file list, and from then on nothing is
  read from KMS as them, by the agent or by a build in advance. **Sign in** is
  one press and signs them in with their email again. A member KMS refused sees
  why, with **Sign in** to retry once KMS has a user for them; a refused
  sign-in is not sent to KMS again for five minutes.
- **An admin with no KMS user can still save.** When KMS answers the login and
  refuses the admin's email, the form shows a warning and lets the connection be
  saved: the address and API path are proven, the secret key is not (KMS answers
  a wrong key and an unknown email the same way). A member who has a KMS user
  confirms the key with **Check access**. An address that does not answer as KMS,
  or a token KMS refuses after a successful login, still blocks the save.
- **With no signed-in person** (a health sweep, shared indexing) there is nobody
  to sign in as, so no client is built and no call is made.

### Each person's file list

With the secret key, **Indexing** (`index_mode`) can be `metadata` ("File list"):
each person then has a file list of their own, the titles and folders they can
see under the root folder, built by a run that logs in as them. It holds no
article text. `list_files` serves it (filterable and pageable) once it is
built and reads KMS live before that or with `source='live'`; `search_files` and
`read_file` are always live, so KMS decides on every hit and read. A list holds
at most `max_catalog_objects` entries (default 5000) and the walk makes at most
5000 folder calls. Every other variant stays live only.

**Build each person's file list** (`catalog_build`) says when:

- `first_use` (default): on the person's first file tool call or **Check access**,
  in the background, and again when their list is older than 20 hours.
- `nightly`: also in advance. A job that runs every 10 minutes starts builds
  between 00:00 and 06:00 in the organization's time zone, for every active
  member with a verified email, at most 20 per tick (`BOW_MEMBER_FILE_LIST_BATCH`).
  Each build is one login and one tree walk on KMS as that member.

When `auth_type` names a variant whose fields are present, that variant is
used; otherwise a present token wins, then a username and password. A form or an
API call with no `auth_type` is validated as a token.

Failure messages are fixed texts that never carry a URL, a query string, a KMS
response body or a credential. They name what to do for both kinds of
connection ("If this connection uses each person's own KMS account, that person
should reconnect it.").

**Per-user (member) credentials.** On a connection whose auth policy is
"each user signs in", every member saves their own KMS login or token from the
credentials dialog. It is stored on the connection
(`POST /api/connections/{id}/my-credentials`) and only the variant's own fields
are kept. Two typed errors are specific to KMS:

- `connection.kms_token_format` (422): a pasted token that is not plain visible
  ASCII, on save and on the member credential test.
- `connection.kms_use_connection_credentials` (400): the legacy data-source
  route `POST /api/data_sources/{id}/my-credentials` refuses KMS, because the
  runtime reads only the connection-level row. The legacy
  `DELETE /api/data_sources/{id}/my-credentials` also clears the
  connection-level row, so a Disconnect from either place really disconnects.

The member credential test (`POST /api/data_sources/{id}/my-credentials/test`)
builds the test client from the validated fields only, so extra keys in the
request (for example a different `base_url` or `api_prefix`) are dropped for
KMS.

## Who the agent runs as

| Connection | Person | Runs as |
|---|---|---|
| System (shared) | anyone with access | the connection's account or token |
| Each user signs in | a member with saved credentials | that member's own KMS login or token |
| Each user signs in | a member without saved credentials | nobody: the file tools and the Files tab ask the member to connect, and no KMS call is made |
| Each user signs in | an org admin without saved credentials | the connection's system credentials |
| Each user signs in | a data-source owner who is not an admin, without saved credentials | nobody, the same as a member |

The admin fallback is existing platform behaviour for every connector
(`ConnectionService.resolve_credentials`), not something this connector adds.
On a per-user connection it means that an org admin who has not saved their own
login reads with the connection's account, not with their own KMS permissions.
Save your own login to read as yourself.

Owning a data source does not unlock the connection's account (#1622). The status
shown in the UI follows the same rule, so a non-admin owner gets the Connect prompt.

When a KMS connection, or the agent that holds it, has been turned off after
failed connection tests, the file tools say so by name and tell the user to ask
an admin to test it, instead of a generic error.

## Scope

What one identity can see is decided by KMS: its permissions, plus the optional
Layout ID for search. The Root folder ID limits **browsing only**:

- `list_files` and the Files tab start at the root folder, and a `folder:<id>`
  outside the root is refused ("Folder is outside the configured root folder.").
- `search_files` covers everything the identity can see (in the layout, when one
  is set), and `read_file` reads any article or scenario id the identity may
  open, also outside the root folder.

Reads are not bounded by the root because the KMS API cannot filter search by
folder or resolve an item's folders cheaply. The agent's planner is told this in
its file-scope note, and the connection is not presented to it as a scope that
denies everything else.

## Browsing by folder path

The agent's live `list_files` result contains articles and scenarios only (no
folder rows), so the agent drills into a folder by its **path**:

- Every entry has a `path` made of folder names from the root folder (or the
  top level), then `<title>.txt`. Example: `Folder/Subfolder/Reset a password.txt`.
- To open a folder, pass the folder part of an entry's path as `folder_id`
  (`folder_id='Folder/Subfolder'`), with `recursive=true` to include subfolders.
  Paths start below the configured root folder when one is set. A leading or
  trailing `/` is ignored, and `/` alone means the origin, as a blank folder does;
  an empty segment such as `a//b` is refused.
- `folder:<digits>` is also accepted (direct callers, and the folder entries the
  Files tab receives).
- `list_files` with no folder is recursive by default; with a folder it lists
  one level unless `recursive=true`.
- Each title becomes one path segment: markup removed, credentials scrubbed,
  `/` replaced by `-`, control characters removed, at most 200 characters; an
  empty or dots-only title is `untitled`. Two sibling folders with the same
  name get `<name> [<id>]` segments, so every path resolves to exactly one
  folder. A path never reaches a URL: it is checked (at most 25 segments) and
  resolved one tree level per segment.
- Ids are typed: `item:<digits>`, `scenario:<digits>`, `folder:<digits>`
  (1-12 digits). Bare digits read as an article; when no article has that id,
  the read tries a scenario once and labels it `scenario:<digits>` in its
  header. An explicit `item:` id never switches kind.
- Renaming a folder in KMS changes its path.

The planner note the agent receives says, for example: "To open a folder, pass
the folder part of an entry's path as folder_id (for example 'Folder/Subfolder')
with recursive=true; paths start below the configured root folder when one is
set, and folder ids are not shown."

## Online and offline content

KMS marks content Online with status 2 (`statusCode`, `status_id` or `status`,
first one present; `2` or `online`). By default only Online content is shown:
offline articles, scenarios and folders are hidden from search and listings,
and reading an offline article or scenario answers "Not found in KMS
Lighthouse, or not available to this identity." A record with no status field
is shown, and its read checks the status again.

With `include_offline` on, offline content is listed, searched and read too,
and each entry carries `status` `online` or `offline`.

## Limits

| Limit | Value | What happens past it |
|---|---|---|
| Articles and scenarios per search or listing (folders do not count) | `max_results` (default 200, 1-1000), lowered by the tool's own `limit` | Search returns what it found and marks the result **incomplete** (`stop_reason` `max_results`). A listing **stops silently**: neither the `list_files` tool nor the Files tab says it was cut. |
| Search paging | pages of 50, at most 20 pages | More results may exist; the search is marked incomplete. |
| Search query | 200 characters (control characters removed) | The rest is cut, not refused. A 400 from KMS says the query may be too long or the Layout ID wrong. |
| Tree calls per `list_files` call | 40 folder calls, path resolution included | The listing stops silently; a folder that cannot be reached within the bound answers "Folder not found, or beyond the browse limit". |
| Folder path | 25 segments of at most 200 characters each | Refused before any request. |
| Scenario tree | 400 entries (steps, option lines and markers), 40 step fetches, depth 25 | A `(not shown: tree truncated)` marker stands where steps were cut, and the tree ends with `[tree truncated: some steps not shown]`. |
| One HTTP answer | 16 MB, timeouts 10 s (connect) and 60 s (read) | "The KMS Lighthouse response was too large." / "could not be reached." |

The planner note states the listing cap and the 40-call bound, and that a short
listing can be incomplete, so the agent is told to open a specific folder by
its path or to use `search_files`. A search stopped by the tool's deadline or a
cancel keeps the entries found so far.

## Sessions and the login hold

Every tool call builds a new client, so a username/password connection would
log in on every call. Instead, each server process keeps an in-memory session
per identity (base URL, prefix, username, password, gateway headers):

- A session is reused for up to 600 seconds. Nothing is written to disk or the
  database; the pool key is an HMAC with a per-process random secret, not the
  password or a hash of it. The pool holds at most 256 identities; idle ones are
  forgotten first.
- When KMS answers a call with 401 or a redirect, the connector logs in once
  more and retries once. If the fresh session is refused too, the message says
  KMS accepted the login but refused the session (ask the KMS administrator
  whether the account may use the API), not that the password is wrong.
- When KMS **rejects a login** (400, 401, 403, or an answer that is not
  `SUCCESS`), no new login with the same username and password is sent for 300
  seconds, from any client in that process. Calls in that window fail at once
  with the login message plus "New login attempts with this account are paused
  for a few minutes." This keeps a wrong password from locking the KMS account
  through retries or the status sweep. Saving a corrected password is a new
  identity and logs in at once. So is a corrected gateway header: a login the
  gateway turned away for a wrong header is not held against the account.
- **Test connection always logs in fresh**, but it honours the hold. So a
  password changed on the KMS side keeps working for tool calls for up to 600
  seconds in a process that holds a session, while the test reports the real
  state at once.
- A login answer with neither a cookie nor a token is not a session; the
  message asks the KMS administrator whether the account may use the API.
- Each worker process holds its own sessions. No logout is sent (no logout
  endpoint is documented), so every fresh test login leaves one KMS session to
  expire on the KMS side. The platform re-tests system-only connections about
  every 300 seconds; whether that hits a tenant's concurrent-session limit is a
  live-probe item.

The token variant uses none of this: the token is sent as is.

## What article text is used

An article read (`read_file` with `item:<id>`) starts with header lines: Title,
Kind (`article (<sub-type>)`), Version, Language, Updated (ISO date), Summary.
Then the body, in one of two ways:

1. **AI-ready text.** When `/public/item` gives a version and a language, the
   connector asks `ai_answers_item` for the plain text KMS prepares for AI use,
   grouped by tab caption and element caption. It shows **only the elements
   whose names `/public/item` also returned** for the same identity (that answer
   is the permission-filtered view); a repeated element name is shown once.
   Plain AI text is shown as written (scrubbed). An element whose AI text looks
   like markup (anything tag-shaped or a character reference) or is empty is
   rendered from that element's `/public/item` HTML instead.
2. **Item HTML.** When there is no AI text for this read, or none of its
   elements is visible, the `/public/item` elements are converted to plain text
   and grouped by tab, in tab order. Image fields are skipped; an element with
   no known tab goes to a "General" section first.

A failure that concerns only this article's AI text (a 4xx, a plain 500, an
empty or error answer) falls back to the item HTML for this read only; the next
read tries AI text again. A failure that concerns every call (a failed login,
throttling, a redirect, KMS unreachable, a 502/503/504) is reported, never
hidden behind other text.

**Scenarios** (`scenario:<id>`) are requested with `plainText=true` (the PDF
says "content without HTML tags") and rendered as an indented decision tree
under "## Steps": each step's name, text, remark and `Image: <url>` (image token
parameters removed; the image is never fetched), each option as
`- "<label>" ->` with its step one level in. A step seen before renders
`(see step "<name>" above)`; a step that could not be loaded renders
`(step not available)`; when every fetched step failed, the tree starts with
`(some steps could not be loaded)`. Step text is shown as written and scrubbed
for machine credentials; it is not HTML-stripped, because there is no second
source to tell markup from an author's text.

`read_file` returns plain text named `<title>.txt`. `read_raw_bytes` returns the
same text as UTF-8 and honours a byte limit. Reads are always live: KMS content
is never served from the shared read cache.

## Content scrubbing

Everything the connector returns (names, paths, snippets, article and scenario
text) passes through one scrubber. The scope was decided by the product owner:

- **Machine credentials only.** The connector removes credentials that systems
  put into content: secret URL parameters (also camel-case and compound names,
  for example the file-service token in scenario image URLs), values of secret
  structured keys in JSON, YAML, config, env and header lines, JWTs, `Bearer`
  and `Basic` values, and the password in a `user:password@` URL.
- **Authored text is shown as written.** A password or code that a KMS author
  writes in prose ("Password: 1234", "the default PIN is 0000") is content for
  its readers and is not hidden, the same as every other BOW document connector
  (SharePoint, Drive, OneNote, Documentum return content as is).
- **Command examples are authored text too.** Credentials inside command
  examples (`curl -u`, `wget --password`, `mysql -p`) are shown as written.
  Flag rules could not tell a credential from a host and path or other
  colon-separated values on unknown content. A header, a URL password or a
  secret parameter inside a command still goes by its own rule.
- **Never rewrite legitimate content.** KMS content belongs to many companies
  and is unknown in advance, so over-redaction is treated as a defect.
  Placeholders such as `<your api key>` or `${DB_PASSWORD}` are kept.

The scrubber is defence in depth: the text is already visible to the identity
that reads it in KMS.

## Known scrub limitations

These are known and accepted. Each is described as a class; the exact cases are
listed next to `_scrub` in
`backend/app/data_sources/clients/kms_lighthouse_client.py` and pinned by the
regression corpus in `backend/tests/unit/test_kms_lighthouse_content.py`.

**Credential shapes not caught (the value is shown):**

- Credentials in XML element or attribute form.
- A value separated from its key by a non-ASCII space (the Unicode space
  class), or a key and value split by a line break, a block tag, a separator
  control character, or a closing-then-opening inline tag. Only the part after
  the break shows when a token is cut this way.
- Single-word all-caps keys, plain lower-case session keys, and the
  `Authorization: Token` scheme.
- Bearer values made only of letters, dots and hyphens; a Bearer token opened
  by an angle bracket, a CJK corner bracket or an asterisk, a doubled opener,
  a spaced colon, or a token on the line after a bare "Bearer".
- JWTs whose header does not start like a standard JWT header; fullwidth or
  lookalike key names; a bare secret with no name, separator or scheme next to
  it.
- A token-only URL user part (no `:`), a URL user part split by tags, a URL
  scheme longer than 32 characters, a fully percent-encoded standalone token
  URL, and `token=` or `password=` written outside a URL query.
- A real value shaped like a placeholder (a `$VAR`, a template reference, a
  word placeholder), and values under well-known template roots.
- Some compound "...pass" keys whose word before "pass" is not a known service
  or account word; title-case hyphenated labels.
- Credentials in command-line flags (by design, above), and prose secrets (by
  design).

**Content that may be altered (over-redaction, accepted):**

- A camel-case word that starts like a JWT header; URL parameter names that end
  with a secret word (for example `nextPageToken`, `showPassword`); an
  identifier-shaped quoted key mentioned in prose.
- The word after a secret key or scheme word when it is not a credential (for
  example an unquoted placeholder with spaces loses its first word), bracket or
  quote debris next to a redacted value, and some shell examples where a
  `-u name:group` style argument loses its second part.
- A default value inside a variable reference read after a quoted key in prose.

**Rendering caveats:**

- Inline tags that open right after `:` or `=`, or end right before `@`, are
  joined as the page shows them; a split between two elements becomes a space.
- A zero-width joiner kept inside a word becomes a space in a title or snippet
  (not in an article body).
- AI text: plain text with a literal `&amp;` inside a URL can leave a leftover
  `&amp` after a removed parameter; text that has both a character reference
  and `<placeholder>`-style words renders from the item HTML and loses those
  placeholders; some placeholder-shaped bare tag names count as markup; unknown
  block tags are not detected as markup.
- An empty or markup-only element renders an empty heading; a non-string element
  value renders as written.
- Scenario text is plain text by contract. If a tenant returns HTML despite
  `plainText=true`, tags show as written and a credential split by markup or an
  entity is not scrubbed there (a live-probe item).
- A double quote inside an option label is not escaped; continuation steps of a
  step that also has decisions render after its options.

## On-site diagnostics

**When to run it.** No KMS account exists before an install, and the client
network is unknown until then. Run it once the connection is saved: first as the
installer, and again after any failure is fixed. Run it a second time as a
restricted KMS user if a restricted account is available (item 12 below).

**How.** On the Agents page, open the connection (its detail dialog) and press
**Run diagnostics**. It is
shown for KMS connections to people who can manage the connection (`manage_connection`).
A run takes up to 90 s. The API call is
`POST /api/connections/{connection_id}/kms-diagnostics`. Credentials come from
the normal resolution: the caller's own KMS row, or the admin fallback on a
per-user connection. **Copy report** or **Download JSON** gives the report to
send to the BOW engineers. Copying needs a secure context, so on a plain `http`
install use the download.

A connection runs one diagnostics at a time: a second run while one is active
gets a 409 (`connection.kms_diagnostics_running`), shown in the panel. The guard
holds until the run's thread really ends, also when the page stopped waiting for
it. The guard is per process, so on an install with several workers two runs of
one connection can still overlap when they land on different workers. A chunked
answer is cut off at the run's deadline, but a server that trickles an answer of
declared length inside the socket timeout can keep a run, and its guard, past it.

**What it sends.** The same calls the connector makes, through the same code, so
the egress check, the TLS verification and the refusal of redirects all apply:

- One request with no session and no credential, for the network, TLS and expiry
  answers.
- At most one login. A rejected login is never retried, and the login hold is
  respected: a hold or a rejection ends the run and sends nothing else.
- With a token, `/sessionInfo` and one tree read. The connector uses `/sessionInfo`
  for a display name only and ignores any answer there but a 401, so only a 401
  ends the run at that call. Anything else warns, a redirect or no answer included,
  and the tree read decides: a 401 or a redirect there ends the run at stage `login`.
  A 403 or a 400 there warns, and `connector_browse` reports the kind at stage `browse`.
- Read-only GETs: the tree, `/search/full`, `/public/item`, `/ai_answers_item`,
  and the scenario and step routes.
- Calls to the connector's own public methods, right after the session check:
  `connector_browse` is `list_files` with a limit of 10, `connector_search` is
  `search_files` with the first sample query that finds anything, and
  `connector_read` is `read_file` on up to 2 items and 1 scenario from those
  results: a search hit first, then a listed entry, so both kinds of result are read.
  They reuse the one session: inside them a login cannot be sent, so a session
  KMS refuses ends the run at stage `login`. What they read is measured and dropped.
- After a successful login only, one authenticated GET to each other known
  prefix (`/kms/lh/api`, `/api`). A login is never sent to another prefix.

The search calls use fixed text (`a`, `*`, one Hebrew letter, a nonsense word for
the zero-hit check, and runs of the letter `a` for the length check). When a listed
title gives a word of three letters or more, that word is the last sample query. It
is held in memory for the run only and never reaches the report or a log.

Only a call the connector really makes with this configuration can fail a run or
end it. Every other call is an observation: the request with no session, the
other prefixes, query lengths above the connector's 200 characters, the search
with no `layoutId` when a layout is set, the tree call with no parent when a root is
set, and the page after a short page or, with `max_results` of 50 or less, after a
full one: the connector stops at both. Observations count against the budgets, and
a failed one is `warn` or `info` with its status word.

When the request with no session got no answer but later calls reach KMS, `network`
is `warn`, `tls` is `warn` only for a TLS failure on that call and is otherwise
`skipped`, and `expiry` is `skipped`. All three carry `observation_failed` true and
none of them lowers `overall`. After a TLS failure on that call `network` stays
`pass`, because this server did reach the host. So a `pass` can leave item 3
unanswered. That is intended: session expiry does not decide whether users can read
documents, and the `expiry` row says the question got no answer.

**Limits.** At most 60 calls and 90 s. The first call and the login keep the
connector's own read timeout, 60 s, inside the 90 s; every other call gets at most
20 s. Connect and read together fit the time left. Hitting a limit marks the
remaining checks `skipped`. The connector rows have 21 of the 60 calls: a scenario
with many steps can use them up, and then the row is `skipped`, `overall` is `warn`
and the other checks still run. At most 5 items and 2 scenarios are sampled, those
the connector rows read included. `scenario_steps` makes at most 3 step calls per
scenario; `connector_read` makes the step calls `read_file` needs, inside that share. A server
that keeps sending bytes slowly inside the socket timeout can still overrun the
90 s, so the route stops waiting after 95 s and answers with `reason`
`run_timed_out`. That run's results are lost: its `calls_made` is null and
`calls_unknown` is true, because its thread was working and calls may have been
sent. The thread stops at its next call, and a thread that starts late sends nothing.

A gateway in front of BOW with a 60 s read limit can cut a run against a stalled
tenant. Raise the limit for this route, or run it from inside the network.

**What the report holds.** Key names, type names, counts, status codes and
booleans, plus the host, the API prefix, the auth method and the BOW version. It
holds no document title or body, folder name, search hit text, username, full
name, password, token, cookie value, tenant response text or exception text.
Anything that is not a plain identifier is counted, or shown as `other`, and an
element or key name is reported only when it is a plain identifier. The text
stays in English on purpose: it is a report for engineers. Status words are
`http_<status>`, `kms_error` for a 200 with `{"status": "ERROR"}`, or the failure
word (`timeout`, `bad_body`, `slower_than_limit` and so on).

**Proof rows.** `connector_browse`, `connector_search` and `connector_read` are the
verdict; every other row is an observation for the checklist. Each is `pass` only
when the connector returned something usable (text with more than its header lines
for a read), `warn` when it came back empty, and `fail` when it raised, with the
kind of the error or its type name. Their `observed` holds counts and lengths only.

- `connector_browse` passes only with at least one entry that is not a folder. It
  stops at 10 articles and scenarios or 10 tree calls; folders do not count toward
  the 10 entries. When either bound cut the listing, `capped` is true and the summary
  says only part of the tree was proved, and the run spends no more calls going
  deeper. A tenant with nothing to read in the first 10 folders it opens warns,
  however good the rest is.
- `connector_search` tries the next sample query after a refused one. It warns,
  with `queries_refused`, if another query worked, and fails only if every query was
  refused. `search_layout` does the same.
- `connector_read` warns when one entry cannot be read and another could, and fails
  only when every read failed. `failed_reads` counts them.

`overall` `pass` needs all three proof rows `pass`, and no `fail` and no `warn`
other than the manual check. One account cannot prove item 12, so `ai_elements`
always warns and asks for a repeat as a restricted user, but that warning does not
lower `overall`: the report lists it in `manual_checks`, and the panel says one
manual check remains. The panel says "Automatic checks passed", not that every
check passed. Items 10 and 13 are always `skipped`: failed logins are never sent on
purpose, so ask the KMS admin for the concurrent-session limit, the lockout
threshold and whether a logout exists. Any other warning, or any other skipped
check (including `ai_elements`, and `tls` unless the connection is plain HTTP),
makes `overall` `warn`, except a row with `observation_failed` true, which leaves
`overall` alone. A failed check makes it `fail`.

A check whose last call got no answer ends the run at stage `network` or `tls`, also
when the status arrived and the body then stalled. An earlier call of the check that
got no answer does not. A check whose calls saw a lost session (a 401 or a redirect)
ends the run at stage `login`, unless another call of that check proved the session.

Most calls get a shorter time limit than the connector's 60 s, to fit the budget. A
read that outruns that shorter limit proves nothing about the connector, so it is not
a network failure: the row is `warn` with `slower_than_limit`, the summary says KMS
may still work for users, and the run goes on. A timed-out call that had the
connector's full time is a real `timeout`, and so is a connect that timed out inside
the connector's own 10 s.

**What to do per failed stage.**

| `failed_stage` | Meaning | What to do |
|---|---|---|
| `network` | DNS failure, refused, timeout, `blocked_route`, `run_timed_out`, `egress_blocked` or `bad_settings` | Check the URL, DNS and the firewall from this server. `blocked_route`: a firewall or a missing route (no route to the host or the network, or access denied). `run_timed_out`: KMS may be stalling; run it again. `egress_blocked`: the host is refused by `security.block_private_outbound`. `bad_settings`: the saved URL, API path prefix or Allow HTTP cannot be used, so nothing was sent. A proxy is not supported (see Known limitations). |
| `tls` | `untrusted_certificate` (with OpenSSL's `verify_code`), `tls_failed` or `ca_bundle_unreadable` | Add the CA to `REQUESTS_CA_BUNDLE`. A device that intercepts TLS needs its CA added. An expired certificate or a host name mismatch has its own summary. `ca_bundle_unreadable`: the file `REQUESTS_CA_BUNDLE` names cannot be read, so nothing was sent. |
| `login` | Rejected, held, `credentials_unavailable`, no session in the answer, `session_refused`, or `server` for a token | Check the username and password or the token. A rejection can also come from a device in front of KMS, or from a login with an unexpected shape. After a rejection wait five minutes, because of the login hold, before running it again. `session_refused`: KMS accepted the login but refused its session on the next call; ask the KMS admin whether the account may use the API. |
| `browse` | The connector could not list the tree (`connector_browse` names the kind, `forbidden` or `bad_request` for a 403 or a 400), or the tree could not be read | Check the API prefix and the account's KMS permissions. With no Root folder ID, try setting one. |
| `search` | The connector could not search, every sample query failed on `/search/full`, the page after a full page was refused when the connector asks for it, or the connector would refuse the answer (`not_records`, or `non_numeric_id` when no record has a numeric id) | If a Layout ID is set, see `search_layout` for the answer with and without it. Records with no numeric id beside usable ones are not a failure: the connector skips them, so the check warns and counts them in `unusable_records`. `bad_body` or `bad_encoding` on any check means KMS answered but its body broke after the status; a device in front of KMS is the first thing to check. |
| `read` | The connector could not read any entry it listed (`connector_read` names the kinds), or no sampled item could be read | Check the account's KMS permissions. Send the report to the BOW engineers. |

## Known limitations and follow-ups

Platform findings that are not KMS-specific are listed here so they are not lost:

- **Owner credentials** (every connector): owning a data source does not unlock
  the connection's account (#1622). `test_owner_who_is_not_an_admin_connects_with_their_own_login` pins it.
- **Owner query identity** (OAuth connections only, so not KMS): `is_admin_or_owner`
  lets a data-source owner pick the service account on delegated connections.
- **Credential-store split** for Documentum and on-prem SharePoint is unchanged
  (fixed here for KMS only).
- **Creator per-connection grant:** a creator later demoted to member keeps a
  per-connection manage grant (observation; may be intended).
- **Member credential test and auth policy:** the per-user credential test does
  not check the connection's auth policy (observation, every connector).

KMS-specific follow-ups:

- **No proxy support.** KMS calls ignore `HTTPS_PROXY` and the other proxy
  variables (`trust_env=False`). A site that reaches the internet only through a
  proxy cannot use this connector; the diagnostics show that as a `network`
  failure.
- The listing cap and the 40-call bound are silent in the tool output (stated in
  the planner note); search reports "may be incomplete" also when the cap fills
  exactly on a full last page.
- A plain server error (500) while a folder lookup by id opens a hidden
  (offline) branch counts as that branch's failure, so the lookup can answer
  "Folder not found" instead of a server error (never a false "outside the
  root").
- The 400-entry scenario budget is shared across a scenario's options, so a very
  wide first level can crowd out later options.
- Step fetches have no deadline of their own (at most 40 fetches times the read
  timeout).
- The agent-tool helper that names an inactive KMS connection repeats the
  resolver's matching order (drift risk); with several file connections on one
  agent it may pick the first file connection of a matched agent; the
  `group_by='folder'` path returns the raw client error (pre-existing).
- In the credentials dialog, a field-level KMS validation detail can be hidden
  behind the generic validation message.
- Before a PR (P11): replace the placeholder icon with the official logo, run
  the frontend `.mjs` test where `node_modules` exists, have the new error
  translations reviewed by native speakers, and do the live UI pass.

## Not supported

- A content (full-text) index: a person's file list holds titles and folders only.
- KMS AI answers (`/ai_answers`), suggest, categories, and global filters as a
  search option (Test connection only uses that call to check Layout ID).
- Glossary terms, related items, attachments, and fetching images.
- A catalog or content index: no sample names in the agent prompt, no
  `group_by='folder'`, a file count of 0, and no entry in the integrations
  harness (`backend/tests/integrations/ds_clients.py`, which needs a catalog).
- OAuth or single sign-on, and any write to KMS.

## Privacy

- Request URLs are never logged: the login sends the password in the query
  string, so while a KMS request is in flight urllib3's request lines are
  dropped for that thread only (other connectors' logs are unchanged).
  The connector logs only a fixed operation name, the HTTP status and the
  duration, plus fixed-text lines for the login hold and refusals.
- Error messages are fixed texts with no URL, query, response body, title, id
  or credential; any unexpected failure becomes a fixed "returned an error or
  an unexpected response" message, logged by exception class name only.
- Redirects are never followed; images and links are never fetched; scenario
  image URLs and article text lose their token parameters (see
  [Content scrubbing](#content-scrubbing)).
- Saved credentials are stored encrypted by the platform and are not returned
  by the connection API; validation errors never echo the rejected value.

## Verification boundary

Built and tested against a mock built from the public API PDF (KMS Lighthouse
Public API Documentation 5.0) plus the login call found in a public test
repository; no real tenant was contacted. The mock is
`tools/kms_lighthouse/mock_kms_server.py`
(`python tools/kms_lighthouse/mock_kms_server.py --port 8096`), and it is the
boundary every unit and e2e test mocks. Everything the PDF leaves open (the
prefix per endpoint, cookie or token sessions, the expiry answer, the type
names of scenarios, date order, the query length limit, session limits, AI-text
permissions) is handled defensively and listed in the
[live-probe checklist](#live-probe-checklist). The UI has not yet had its
live pass on a running stack. In particular, the diagnostics panel's timed-out
state (`calls_unknown` true, `calls_made` null) needs a render in a browser.

## Live-probe checklist

There is no tenant. When one exists, probe each item and record the answer
here; each answer either confirms a default or changes one constant or setting.

1. Which prefix serves each endpoint (`/kms/lh/api/...` or `/api/...`),
   especially `ai_answers_item`.
2. Whether `/login` sets a cookie, returns `data.token`, or both, and the
   session lifetime.
3. The expiry answer (401 or a redirect).
4. Whether a tree call without `parentId` returns the top level (or `SUCCESS`
   with `[]`).
5. The `type` and `subType` of scenarios in search and in the tree.
6. Whether item and scenario ids share one space.
7. The day/month order of `dd/mm/yyyy` dates.
8. Whether `/search/full` needs `layoutId`.
9. The longest query `/search/full` accepts.
10. The concurrent-session limit per account and the failed-login lockout
    threshold.
11. The actual types of `tabId` and `tabs[].id`.
12. Whether `ai_answers_item` filters elements by the caller's permissions the
    way `/public/item` does, and whether its `element_name` values match the
    `/public/item` `elements` keys.
13. Whether KMS has a logout endpoint that ends a `/login` session, and, with
    item 10, whether the status-sweep probe churn (a new session about every
    300 s per system-only connection) hits the concurrent-session limit. If it
    does, `test_connection` gains a logout after the probe.
14. Whether `ai_answers_item` `element_text` is plain text on a real tenant, and
    what a tenant without the AI module answers (a 403, a 404, or an empty
    answer).
15. Whether scenario requests with `plainText=true` really return plain text
    (no tags or entities in step text, labels and names).
16. Whether a 406 comes only from step fetches (the mock answers 406 without
    the v2 Accept header); a step that answers 406 renders
    `(step not available)` and the not-loaded note.
17. The real zero-hit `/search/full` answer and the name of its total field (the
    client accepts `total`, `totalResults` or `numFound` equal to 0).
18. Whether `/search/full` caps rows per page on the server side (a short page
    ends paging).
19. Whether `/login` accepts the credentials in the request body (`data=`)
    instead of the query string (`params=`). If it does, the password can leave
    the URL with a one-line change.
20. The real path of `ai_answers_item`: the API doc's endpoint section gives
    `/api/ai_answers_item`, its overview table lists it under the shared prefix.
    Item 1's `prefix` check covers it as far as one call can.

## Checklist items and diagnostics checks

The on-site diagnostics answer the checklist above as far as one account
and one safe read-only call can. Each `id` is a row of the report's `checks`.
Run it at the install, then record the answers here.

| Item | Check | What it reports |
|---|---|---|
| 1 | `prefix` | One authenticated GET per other known prefix; status and whether it served (`ai_answers_item` when an item was read, else the tree) |
| 2 | `login` | Login status, cookie count and plain names, whether `data.token` exists, top-level key names. One run cannot measure the session lifetime |
| 3 | `expiry` | The status of a request with no session, and whether it redirected |
| 4 | `top_level` | Records at the top level, and at the root folder when one is set |
| 5 | `types` | Counts of `type` and `subType` in the tree and in search |
| 6 | `id_overlap` | Item ids, scenario ids and shared ids in the sample |
| 7 | `dates` | Whether any first or second date field goes over 12 |
| 8 | `search_layout` | Status and rows with and without `layoutId` when one is set |
| 9 | `query_length` | The longest accepted of three sizes, up or down from the connector's limit |
| 10 | `concurrent_sessions` | Always skipped: ask the KMS admin. Failed logins are never sent on purpose |
| 11 | `field_types` | Python type names of `tabs[].id` and `elements.*.tabId` |
| 12 | `ai_elements` | Element names only in the AI text or only in the item, and the common count. Always `warn`: repeat as a restricted user |
| 13 | `logout` | Always skipped: ask the KMS admin |
| 14 | `ai_text` | Plain, ambiguous and blank counts; the status codes when the module is absent |
| 15 | `scenario_text` | Scenario strings with a tag or an entity |
| 16 | `scenario_steps` | Status codes seen on step fetches |
| 17 | `zero_hit` | Status, top-level and search-block key names, whether the connector can read it |
| 18 | `page_rows` | Rows returned against rows requested, and the next page: a call the connector makes after a full page when `max_results` is above 50, otherwise an observation |
| - | `network` | Whether this server reached KMS; else `dns`, `refused`, `timeout`, `blocked_route` or `connection_failed` (`egress_blocked` when the check runs before any call, `run_timed_out` when the route gave up on the run) |
| - | `tls` | Whether the certificate is trusted; else `untrusted_certificate` (with the integer `verify_code`), `tls_failed` or `ca_bundle_unreadable` |
| - | `session` | One read after the login, or with the API token, at the root when one is set: a refused session (`session_refused`) or token (`rejected`) ends the run at stage `login` |
| - | `connector_browse` | `list_files` itself: entries listed, entries that are not folders, tree calls, and `capped` when 10 articles and scenarios or 10 tree calls cut the listing (folders do not count toward the 10). A proof row: `overall` `pass` needs all three |
| - | `connector_search` | `search_files` itself: entries found and queries tried |
| - | `connector_read` | `read_file` itself on a search hit, a listed entry, and more up to 2 items and 1 scenario: reads, usable, header-only, characters of body, `failed_reads`, and the kinds of error |
