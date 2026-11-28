# Agent sandboxes — corporate proxies, internal hosts and custom CAs

Status: **built, except the SSH jump host.** Raised in the design review of PR #1941
(point 10), parked on 27 Nov 2026, built on 28 Nov 2026 on the same branch. The
decisions taken are under "What was built and decided"; the original analysis is kept
below it as the record of why.
Scope: what a sandbox can reach, and how, on networks that are not "a server with
direct internet access".
Related: `docs/design/agent-sandboxes.md` (sections "Network policy and egress" and
"Deferred").

## What was built and decided

| Item | Outcome |
|---|---|
| 1. Outbound corporate proxy | **Built.** A server compute names its proxy, user name and password. |
| 2. Internal hosts | **Built**, by address range, per environment. |
| 3. Custom CA | **Built.** Per server compute. |
| 4. `NO_PROXY` | **Built.** Extra entries per server compute. |
| 5. Saying what works | **Built.** The policy hints and the agent's description say only HTTP and HTTPS work and what is out of reach. |
| 6. Host level | **Partly.** A failed image pull that looks like a network failure says how to set the Docker daemon's proxy. An SSH jump host is **not built**. |

### Internal networks: the decisions

- **Per environment** (`internal_networks`), so "who may reach it" is the same question
  as "who may use this environment". It applies under every network policy; with `none`
  it gives "no internet, the internal mirror only".
- **By address range, never by name.** A name allowed today can resolve somewhere else
  tomorrow, and the proxy's rule for a name bypasses its address rules. A range is what
  is actually opened, and it is what the firewall can enforce. A single host is a `/32`.
- **Never openable**, whatever is listed: loopback, link-local (the cloud metadata
  address), the server's own addresses, BoW's address, the sandbox network. A range must
  be `/8` or narrower and may not cover loopback or link-local.
- **Any port** in an allowed range. No per-port list.
- **Who may set it:** `manage_sandboxes`, like the rest. The change is audited, and the
  environment carries a standing warning that says code can connect there and send
  report data there.
- **Two layers enforce it.** The egress proxy's rule per sandbox (never-list, then the
  environment's ranges, then every other private range refused, then the policy). And
  the host firewall, which otherwise drops everything from the sandbox network to a
  private address: it admits only the egress proxy to the ranges in use on that server
  (`EGRESS_ALLOW`), never a sandbox directly.

### Outbound proxy, CA, NO_PROXY: how

- Settings of the server compute, in its own form: outbound proxy address, user name,
  password (a stored secret), extra CA certificates (PEM), extra `NO_PROXY` entries.
- The egress proxy forwards allowed traffic through the outbound proxy. The plugin takes
  a plain-HTTP outbound proxy only on localhost, so for one on another host BoW runs a
  small TCP relay beside the egress proxy (`bow-sbx-upstream`, `socat`, no capabilities).
  An HTTPS outbound proxy is used directly.
- The CA file given to sandboxes is the server's own trusted roots followed by the
  operator's certificates, mounted read-only, with `SSL_CERT_FILE`,
  `REQUESTS_CA_BUNDLE`, `PIP_CERT`, `NODE_EXTRA_CA_CERTS`, `CURL_CA_BUNDLE` and
  `GIT_SSL_CAINFO` pointing at it.
- The proxy variables in a sandbox still cannot be overridden by an environment's own
  variables. That is deliberate: the egress proxy is the only way out.

### Limits to know

- **The proxy password is written into the egress proxy's configuration on the server**
  (a root-only directory), as well as stored encrypted in BoW.
- **Settings apply to sandboxes created after the change.** An existing sandbox keeps
  the route and variables it was created with until it is recreated.
- **With an outbound proxy, the "refuse private ranges" rule is evaluated before the
  proxy**, on what the name resolves to on the server. What the outbound proxy itself
  can reach beyond that is the customer's proxy's policy.
- **The egress proxy must be able to resolve names.** On a network where only the
  outbound proxy resolves public names, the address rules cannot be evaluated. Not
  tested; the test network resolves names.
- **The two host images changed** (`sandbox-caddy` gained `socat`, `sandbox-firewall`
  the `EGRESS_ALLOW` rules). Servers must run the rebuilt images. Repair now recreates a
  support container when its tag points at a new build.
- **No SSH jump host.**

### Verified on real servers (28 Nov 2026)

Two servers in one private network; the second played the internal host, the corporate
proxy (Squid) and the TLS-inspecting proxy (mitmproxy). Over real routing between them:

- no internet plus one internal address: that host answers; another private address,
  the server itself, the metadata address and the internet are refused;
- a range that contains the server's own address still does not open the server;
- an environment without internal ranges cannot reach the internal host, as before;
- with an outbound proxy set, the internet is reached, and the proxy's own log shows the
  requests arriving from the sandbox server;
- behind the inspecting proxy, HTTPS fails with a certificate error without the CA, and
  works with it, for Python, `requests`, `curl` and `pip`.

Not verified: an outbound proxy that requires a login; an HTTPS outbound proxy; a
network with no direct route to the internet at all (the test server has one, so a
missed code path would not have failed); Node and Go clients with the CA.

## Why this matters

Phase 1 works on a server that reaches the internet directly. Many enterprise
networks do not look like that:

- outbound traffic must go through the company's own proxy;
- packages come from an internal mirror (Artifactory, Nexus) on a private address;
- the proxy inspects TLS, so every client must trust the company's CA.

On such a network the `registries`, `allowlist` and `full` policies are all broken
today, and "packages only from our mirror" cannot be configured at all. The reviewer
listed items 1 to 3 below as ship blockers. Our position at the time of parking: they
block customers behind a proxy, not the feature itself, which is off by default. That
disagreement is open and is the product owner's to settle before release.

## How it works today

| What | Where | Behaviour |
|---|---|---|
| Proxy variables in the sandbox | `drivers/docker_ssh/commands.py`, `sandbox_environment` | `HTTP(S)_PROXY` point at the host's egress proxy. They are set **after** the environment's own variables, so an admin cannot override them |
| `NO_PROXY` | same function | Hard-coded to `localhost,127.0.0.1` |
| Private addresses | `commands.py`, `PROXY_DENIED_RANGES` and `egress_route` | Private, link-local, loopback and carrier-grade NAT ranges are refused under **every** policy, first in the access list |
| Egress proxy | Caddy with the `forwardproxy` plugin, one route per sandbox | Connects straight to the destination. No upstream proxy |
| DNS | none inside the sandbox on restricted policies | The proxy resolves names |
| Protocols | proxy only | Only proxy-aware HTTP and HTTPS work, under every policy including `full` |
| Trust store | the image's own | Nothing is mounted or injected |
| Image pulls | `drivers/docker_ssh/host.py`, `pull` | Uses the server's Docker daemon as it is configured. Bootstrap neither sets nor checks a daemon proxy |
| Reaching the server | `drivers/docker_ssh/ssh.py` | Direct SSH. No jump host |

## The six items (the original analysis)

### 1. Upstream corporate proxy

**Need:** the egress proxy must forward through the customer's proxy.
**Sketch:** the `forwardproxy` plugin has an `upstream` setting. Add a setting on the
compute (the proxy URL), with its username and password stored as a credential, never
in config. Apply it when the egress proxy's config is written at bootstrap.
**Open questions:**
- Per compute only, or also overridable per environment?
- Does `upstream` in the pinned plugin version support authenticated HTTPS upstreams?
  Check before designing around it.
- With an upstream proxy, our "refuse private ranges" rule sees only the proxy's
  address. The domain list still applies; the private-range rule no longer protects
  anything on the far side of the upstream proxy. Say so in the UI.

### 2. Internal hosts (the risky one)

**Need:** allow a sandbox to reach named internal services that resolve to private
addresses: a package mirror, a Git server, an internal API.
**Why it is risky:** the design promises that a sandbox can never reach the internal
network. This item breaks that promise on purpose. Report data enters a sandbox, so
anything a sandbox can reach is a place data can go, and a place model-written code can
attack from.
**Decisions needed before any code:**
- **Granularity.** Per environment (like the allowlist), per compute, or both? An
  environment-level list keeps "who may reach what" next to "who may use it".
- **By name, by address range, or both?** A name is what admins think in. But a name
  that is allowed today can resolve to a different private address tomorrow (DNS
  rebinding, or simply a changed record). Options: resolve once and pin; allow only
  when the name resolves inside a declared range; or require both a name and a range.
- **Who may set it.** `manage_sandboxes` is enough for everything else. Reaching into
  the internal network may deserve its own permission, or at least its own audit event
  and a visible warning on the environment.
- **Ports.** Any port on an allowed host, or a declared list?
- **Interaction with `none`.** Does "no internet, internal mirror only" exist as a
  policy? It is probably the most asked-for combination.
**Never allow, whatever the list says:** the cloud metadata address, loopback, the
sandbox network itself, and the host's own addresses.

### 3. Custom CA bundle

**Need:** TLS-inspecting proxies re-sign every certificate. Without the company's CA,
`pip`, `npm` and `requests` all fail.
**Sketch:** the admin uploads a CA bundle (per compute, since it describes that
network). The driver writes it on the host and mounts it read-only into every sandbox,
and sets `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `PIP_CERT`, `NODE_EXTRA_CA_CERTS`
(and `GIT_SSL_CAINFO`, `CURL_CA_BUNDLE`).
**Open questions:**
- Replace the image's bundle, or append to it? Appending needs the image's bundle,
  whose path differs between Debian and Alpine. Mounting a combined bundle that BoW
  builds from a known public set plus the customer's CA avoids reading the image.
- Go reads the system pool, not an environment variable, on most setups.
  `SSL_CERT_FILE` is honoured by Go on Linux; verify.
- A CA is not a secret, but it is security-relevant: audit changes to it.

### 4. `NO_PROXY` configurable

**Need:** traffic to allowed internal hosts must not be sent to a proxy that cannot
reach them, depending on the topology.
**Sketch:** compute it from the internal-hosts list (item 2) and let the admin add
entries. Small, but pointless before item 2: with every private address refused there
is nothing useful to put in it. That is why it was not done on its own.

### 5. Say that only proxy-aware HTTP and HTTPS work

**Need:** under `full`, people will expect `git clone git@...`, a database driver or a
raw socket to work. They do not. That can stay a deliberate choice; it must be stated.
**Where:** the network policy hints in the environment form (`sandbox.network.*` in the
locale catalogs) and the agent-facing descriptions in
`backend/app/services/sandbox/prompt.py` (`NETWORK_EXPLANATIONS`), so the agent stops
trying things that cannot work.
**Size:** a few strings. This one is safe to do at any time, with or without the rest.

### 6. Host level

- **Docker daemon proxy.** Behind a proxy, image pulls at bootstrap fail with a bare
  Docker error. Bootstrap should at least detect it (a pull that fails with a network
  error while the server cannot reach the registry directly) and say what to configure.
  Setting the daemon's proxy for the operator is a bigger step and changes host
  configuration outside BoW's own directory.
- **SSH jump host.** Some servers are only reachable through a bastion. `asyncssh`
  supports a tunnel connection; it needs its own host key pinning and its own
  credential.

## Suggested order when this is picked up

1. Item 5. No design needed.
2. A short written decision on item 2 (the questions above), agreed before code.
3. Items 2 and 4 together.
4. Items 1 and 3 together: a customer behind a proxy usually needs both.
5. Item 6.

## What is needed to test it

None of this could be verified on the phase 1 test server, which has direct internet
access. Before building, set up:

- a forward proxy the server must use (Squid is enough), with and without
  authentication;
- the same proxy doing TLS inspection with its own CA;
- an internal package mirror on a private address (a `devpi` or Verdaccio container on
  a second private network is enough);
- a server with no direct route to the internet, so that a missed code path fails
  instead of silently working.

The live script `tools/agent/agent_sandbox_live.py` is the place to add a run against
that setup.

## Source

The review text, for reference (PR #1941, "Design feedback", point 10):

> `sandbox_environment()` hard-codes `HTTP(S)_PROXY` to the egress Caddy and
> `NO_PROXY=localhost,127.0.0.1`, after the environment's own variables, so an admin
> can't override them. The egress route refuses private, link-local and loopback ranges
> under every policy.
>
> - No upstream corporate proxy.
> - Internal hosts are always blocked.
> - No custom CA.
> - `NO_PROXY` isn't configurable.
> - Only proxy-aware HTTP/S works, even under `full`.
> - Host level: bootstrap doesn't set or check the Docker daemon's proxy; there's no
>   SSH jump host or bastion option.
