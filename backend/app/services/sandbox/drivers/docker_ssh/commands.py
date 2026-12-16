"""Command templates and the configuration documents they send. Pure functions.

Every command the driver runs on a server is built here as an argument list;
the SSH layer quotes it. Nothing in this module talks to a server, so the
exact commands, routes, proxy rules and firewall settings for a given spec
can be checked in unit tests.
"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from app.services.sandbox.drivers.base import (
    POLICY_ALLOWLIST, POLICY_FULL, POLICY_NONE, POLICY_REGISTRIES, EgressRecord, MountSpec, SandboxDriverError, SandboxSpec,
)
from app.services.sandbox.drivers.docker_ssh import layout
from app.services.sandbox.drivers.docker_ssh.layout import Addresses

_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,499}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

# Destinations the egress proxy never connects to, whatever the policy: a
# domain that resolves into one of these is refused as well.
PROXY_DENIED_RANGES = [
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16",
    "127.0.0.0/8", "0.0.0.0/8", "::1/128", "fc00::/7", "fe80::/10",
]


def labels(instance_id: str, **extra: str) -> List[str]:
    out = ["--label", f"{layout.LABEL_INSTANCE}={instance_id}"]
    for key, value in extra.items():
        out += ["--label", f"bow.{key}={value}"]
    return out


# ── network ──────────────────────────────────────────────────────────────


def network_create(addr: Addresses, instance_id: str) -> List[str]:
    """The private sandbox network. Inter-container traffic is switched off in
    Docker itself: that loads br_netfilter and drops sandbox-to-sandbox
    traffic even when BoW's firewall helper is not running. IPv6 stays off."""
    return [
        "docker", "network", "create", "--driver", "bridge",
        "--subnet", addr.subnet, "--gateway", addr.gateway,
        "-o", f"com.docker.network.bridge.name={layout.BRIDGE}",
        "-o", "com.docker.network.bridge.enable_icc=false",
        *labels(instance_id), layout.NETWORK,
    ]


# ── sandbox container ────────────────────────────────────────────────────


# Where the CA bundle is mounted in a sandbox, and the variables the common
# tools read it from (OpenSSL and Python, requests, pip, Node, curl, git).
CA_BUNDLE_IN_SANDBOX = "/etc/bow/ca-bundle.crt"
CA_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT", "NODE_EXTRA_CA_CERTS", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO")


def sandbox_environment(spec: SandboxSpec, addr: Addresses, *, no_proxy: Sequence[str] = (),
                        ca_bundle: bool = False) -> Dict[str, str]:
    """Everything injected as environment variables: the environment's own
    variables and secrets, plus the proxy settings its network policy needs.

    The proxy variables are set after the environment's own, on purpose: the
    egress proxy is the only way out, so a different value could only break
    things. What an operator may add is ``no_proxy`` entries and a CA bundle."""
    env: Dict[str, str] = {}
    env.update({str(k): str(v) for k, v in spec.env.items()})
    env.update({str(k): str(v) for k, v in spec.secrets.items()})
    env["HOME"] = "/workspace/.home"
    env["SANDBOX_ID"] = spec.sandbox_id
    if spec.network_policy != POLICY_NONE or spec.internal_networks:
        proxy = f"http://{addr.egress}:{layout.EGRESS_PORT}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[name] = proxy
        extra = [str(entry).strip() for entry in no_proxy if str(entry).strip()]
        env["NO_PROXY"] = env["no_proxy"] = ",".join(dict.fromkeys(["localhost", "127.0.0.1", *extra]))
    if ca_bundle:
        for name in CA_VARIABLES:
            env[name] = CA_BUNDLE_IN_SANDBOX
    return env


def ca_bundle_write(path: str) -> List[str]:
    """Write the CA bundle sandboxes are given: the server's own trusted roots
    followed by the operator's certificates (read from standard input). The
    variables above replace a tool's default store, so the public roots must
    be in the file too."""
    return ["sh", "-c", '{ cat /etc/ssl/certs/ca-certificates.crt 2>/dev/null; cat; } > "$1" && chmod 644 "$1"', "sh", path]


def env_file(env: Mapping[str, str]) -> str:
    """Docker ``--env-file`` content. Values are taken literally by Docker, so
    the only thing that cannot be represented is a line break."""
    lines = []
    for name, value in env.items():
        if "\n" in value or "\r" in value or "\n" in name or "=" in name:
            raise SandboxDriverError(
                f"The variable '{name}' contains a line break, which a sandbox cannot receive.", code="invalid_config",
            )
        lines.append(f"{name}={value}")
    return "\n".join(lines) + "\n"


def sandbox_run(spec: SandboxSpec, *, ip: str, runtime: str, instance_id: str, env_file_path: str,
                ca_bundle: bool = False) -> List[str]:
    """``docker run`` for one sandbox. The runtime is always named, so nothing
    depends on Docker's default runtime."""
    name = layout.sandbox_container(spec.sandbox_id)
    for label, value in (("image", spec.image), ("sandbox id", spec.sandbox_id)):
        # Quoting keeps a value one argument; this keeps it from being read as an option.
        if not _REFERENCE.match(str(value)):
            raise SandboxDriverError(f"The {label} is not valid: it must start with a letter or digit.", code="invalid_config")
    if not _HEX64.match(spec.token_sha256):
        raise SandboxDriverError("The sandbox token hash is malformed", code="invalid_config")
    resolv = layout.RESOLV_FULL if spec.network_policy == POLICY_FULL else layout.RESOLV_NONE
    memory = f"{int(spec.memory_mb)}m"
    return [
        "docker", "run", "-d", "--name", name, "--hostname", "sandbox",
        *labels(instance_id, sandbox=spec.sandbox_id),
        "--network", layout.NETWORK, "--ip", ip,
        "--runtime", runtime,
        "--user", f"{layout.RUN_UID}:{layout.RUN_UID}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", str(int(spec.pids_limit)),
        "--cpus", f"{float(spec.cpus):g}",
        "--memory", memory, "--memory-swap", memory,
        "--read-only", "--tmpfs", f"/tmp:rw,exec,size={layout.TMPFS_MB}m,mode=1777",
        "--env-file", env_file_path,
        "-v", f"{layout.workspace_mount(spec.sandbox_id)}:/workspace",
        "-v", f"{layout.SANDBOXD_PATH}:/usr/local/bin/sandboxd:ro",
        "-v", f"{resolv}:/etc/resolv.conf:ro",
        *(["-v", f"{layout.CA_BUNDLE}:{CA_BUNDLE_IN_SANDBOX}:ro"] if ca_bundle else []),
        *mount_args(spec.mounts),
        "-w", "/workspace",
        "--entrypoint", "/usr/local/bin/sandboxd",
        spec.image,
        "--grpc-port", str(layout.SANDBOXD_GRPC_PORT), "--rest-port", str(layout.SANDBOXD_REST_PORT),
        "--root-dir", "/workspace", "--auth-token-sha256", spec.token_sha256,
    ]


# ── volumes ──

_VOLUME_PATH = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
# Directories that must never be handed to a sandbox, whole or in part.
_FORBIDDEN_SOURCES = ("/proc", "/sys", "/dev", "/etc", "/boot", "/root", "/run", "/var/run", "/var/lib/docker",
                      "/var/lib/containerd", "/usr", "/bin", "/sbin", "/lib", "/lib64", layout.ROOT)


def _clean_path(value: Any, what: str) -> str:
    path = str(value or "").strip()
    if not _VOLUME_PATH.match(path) or ".." in path.split("/") or "//" in path:
        raise SandboxDriverError(
            f"{what} must be an absolute path made of letters, digits and . _ - @ + /", code="invalid_config",
        )
    return path.rstrip("/") or "/"


def volume_source(value: Any) -> str:
    """A volume's directory on the server, checked. Never the system's own
    directories, Docker's, or BoW's."""
    path = _clean_path(value, "A volume's path on the server")
    if path == "/" or any(path == bad or path.startswith(bad + "/") for bad in _FORBIDDEN_SOURCES):
        raise SandboxDriverError(f"{path} cannot be used as a volume: it is a system directory.", code="invalid_config")
    return path


def _mount_source(mount: MountSpec) -> str:
    source = volume_source(mount.source)
    if mount.subpath:
        source = _clean_path(f"{source}/{str(mount.subpath).strip('/')}", "A volume subpath")
    return source


def mount_prepare(mounts: Sequence[MountSpec]) -> List[List[str]]:
    """Before the container starts: a writable per-report directory inside a
    volume is created and given to the run user. A read-only mount and a
    volume's own root are the operator's to provide."""
    commands: List[List[str]] = []
    for mount in mounts:
        if mount.subpath and not mount.read_only:
            source = _mount_source(mount)
            commands.append(["install", "-d", "-m", "700", "-o", str(layout.RUN_UID), "-g", str(layout.RUN_UID), source])
    return commands


def mount_args(mounts: Sequence[MountSpec]) -> List[str]:
    """``--mount`` arguments. Bind mounts with no propagation; read-only unless
    the environment asked for a writable one. The container has no capabilities
    and cannot gain privileges, so a setuid file on a volume gives it nothing."""
    args: List[str] = []
    for mount in mounts:
        target = _clean_path(mount.path, "A mount path in the sandbox")
        spec = f"type=bind,source={_mount_source(mount)},target={target},bind-propagation=rprivate"
        args += ["--mount", spec + (",readonly" if mount.read_only else "")]
    return args


def workspace_create(sandbox_id: str, disk_mb: int) -> List[List[str]]:
    """A size-limited workspace: a sparse ext4 image, owned by the run user,
    loop mounted on the host. This is the sandbox's disk limit."""
    image, mount = layout.workspace_image(sandbox_id), layout.workspace_mount(sandbox_id)
    return [
        ["mkdir", "-p", mount],
        ["truncate", "-s", f"{int(disk_mb)}M", image],
        ["mkfs.ext4", "-q", "-F", "-m", "0", "-E", f"root_owner={layout.RUN_UID}:{layout.RUN_UID}", image],
        workspace_mount(sandbox_id),
    ]


def workspace_export(sandbox_id: str) -> List[str]:
    """The workspace as a gzip tar on standard output. Numeric owners, so it
    unpacks the same on another server. ``lost+found`` is the filesystem's own."""
    return ["tar", "-C", layout.workspace_mount(sandbox_id), "--numeric-owner", "--exclude=./lost+found",
            "--warning=no-file-changed", "--ignore-failed-read", "-czf", "-", "."]


def workspace_import(sandbox_id: str) -> List[str]:
    """Unpack a ``workspace_export`` archive from standard input into a workspace.
    Absolute names and ``..`` are refused by tar itself; nothing is unpacked
    outside the workspace mount."""
    return ["tar", "-C", layout.workspace_mount(sandbox_id), "--numeric-owner", "--no-overwrite-dir", "-xzf", "-"]


def workspace_mount(sandbox_id: str) -> List[str]:
    return ["mount", "-o", "loop,nosuid,nodev", layout.workspace_image(sandbox_id), layout.workspace_mount(sandbox_id)]


def resolv_conf(policy_full: bool) -> str:
    if policy_full:
        return "".join(f"nameserver {r}\n" for r in layout.PUBLIC_RESOLVERS) + "options timeout:2 attempts:2\n"
    # No name server of its own: names are resolved by the egress proxy, so DNS
    # cannot be used to send data out. The loopback entry makes lookups fail fast.
    return "# This sandbox has no DNS. Outbound HTTP(S) goes through the egress proxy.\nnameserver 127.0.0.1\noptions timeout:1 attempts:1\n"


# ── support containers ───────────────────────────────────────────────────


def caddy_base_config(address: str) -> Dict[str, Any]:
    """The router: one HTTPS server, a certificate from Caddy's own CA for the
    host's address, and a 404 for any request that names no known sandbox."""
    return {
        "admin": {"listen": "unix//run/caddy-admin/admin.sock"},
        "apps": {
            "http": {"servers": {"sbx": {
                "listen": [f":{layout.CADDY_INTERNAL_PORT}"],
                "routes": [{"@id": "fallback", "handle": [{"handler": "static_response", "status_code": 404}]}],
                "tls_connection_policies": [{"default_sni": address}],
                "automatic_https": {"disable_redirects": True},
            }}},
            "tls": {
                "certificates": {"automate": [address]},
                "automation": {"policies": [{"subjects": [address], "issuers": [{"module": "internal"}]}]},
            },
        },
    }


def egress_base_config() -> Dict[str, Any]:
    """The egress proxy: refuses everything until a sandbox gets a route."""
    return {
        "admin": {"listen": "unix//run/caddy-admin/admin.sock"},
        "logging": {"logs": {
            "default": {"exclude": ["http.log.access.egress"]},
            "egress": {"include": ["http.log.access.egress"], "encoder": {"format": "json"}},
        }},
        "apps": {"http": {"servers": {"egress": {
            "listen": [f":{layout.EGRESS_PORT}"],
            "automatic_https": {"disable": True},
            "logs": {"default_logger_name": "egress"},
            "routes": [{"@id": "deny", "handle": [{
                "handler": "static_response", "status_code": 403,
                "body": "This sandbox has no internet access.\n",
            }]}],
        }}}},
    }


def _support_run(name: str, role: str, image: str, ip: str, instance_id: str, host_dir: str,
                 extra: Sequence[str] = ()) -> List[str]:
    return [
        "docker", "run", "-d", "--name", name, *labels(instance_id, role=role),
        "--network", layout.NETWORK, "--ip", ip, "--runtime", layout.RUNTIME_STANDARD,
        "--restart", "unless-stopped",
        "--cap-drop", "ALL", "--cap-add", "NET_BIND_SERVICE", "--security-opt", "no-new-privileges",
        *extra,
        "-v", f"{host_dir}/admin:/run/caddy-admin",
        "-v", f"{host_dir}/data:/data", "-v", f"{host_dir}/config:/config",
        "-v", f"{host_dir}/etc:/etc/caddy:ro",
        image, "caddy", "run", "--resume", "--config", "/etc/caddy/base.json",
    ]


def caddy_run(image: str, addr: Addresses, instance_id: str, sandbox_port: int) -> List[str]:
    return _support_run(layout.CADDY_CONTAINER, "router", image, addr.caddy, instance_id, layout.CADDY_DIR,
                        extra=["-p", f"{int(sandbox_port)}:{layout.CADDY_INTERNAL_PORT}"])


def egress_run(image: str, addr: Addresses, instance_id: str) -> List[str]:
    return _support_run(layout.EGRESS_CONTAINER, "egress", image, addr.egress, instance_id, layout.EGRESS_DIR)


def firewall_run(image: str, instance_id: str) -> List[str]:
    """The firewall helper needs the host's packet filter, so it always runs
    under the standard runtime on the host network. ``--restart always``: a
    container signalled with ``docker kill`` is treated as manually stopped
    and would not come back after a reboot, so it is reloaded with ``docker exec``."""
    return [
        "docker", "run", "-d", "--name", layout.FIREWALL_CONTAINER, *labels(instance_id, role="firewall"),
        "--network", "host", "--runtime", layout.RUNTIME_STANDARD, "--restart", "always",
        "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW",
        "-v", f"{layout.FIREWALL_DIR}:/etc/bow-sbx:ro", image,
    ]


def firewall_env(addr: Addresses, *, bow_address: Optional[str], full_ips: Iterable[str],
                 sandbox_ports: Iterable[int] = (), egress_allow: Iterable[str] = ()) -> str:
    ports = [layout.SANDBOXD_REST_PORT, layout.SANDBOXD_GRPC_PORT, *[int(p) for p in sandbox_ports]]
    return "".join([
        f"BRIDGE={layout.BRIDGE}\n",
        f"CADDY_IP={addr.caddy}\n",
        f"EGRESS_IP={addr.egress}\n",
        f"CADDY_PORT={layout.CADDY_INTERNAL_PORT}\n",
        f"SANDBOX_PORTS={','.join(str(p) for p in sorted(set(ports)))}\n",
        f'BOW_ADDRESS="{bow_address or ""}"\n',
        f'FULL_IPS="{" ".join(sorted(set(full_ips)))}"\n',
        # Only checked address ranges get here; anything else is dropped rather than written into a shell file.
        f'EGRESS_ALLOW="{" ".join(sorted({internal_network(n) for n in egress_allow}))}"\n',
    ])


# ── admin API calls (run on the host through its local socket) ───────────


def admin_call(host_dir: str, method: str, path: str) -> List[str]:
    """``curl`` to a Caddy admin API on its local socket. The body, if any, is on standard input."""
    argv = ["curl", "-sS", "--max-time", "20", "-o", "/dev/stdout", "-w", "\n%{http_code}",
            "--unix-socket", f"{host_dir}/admin/admin.sock", "-X", method]
    if method in ("PUT", "POST", "PATCH"):
        argv += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
    return argv + [f"http://caddy{path}"]


def router_route_id(sandbox_id: str) -> str:
    return f"sbx-{sandbox_id}"


def egress_route_id(sandbox_id: str) -> str:
    return f"eg-{sandbox_id}"


def router_route(sandbox_id: str, ip: str, ports: Sequence[int] = ()) -> Dict[str, Any]:
    """One route per sandbox, matched on ``X-Sandbox-Id``: gRPC to sandboxd's
    process API, a declared app port when ``X-Sandbox-Port`` names one, and
    everything else to sandboxd's file API. Streaming is never buffered."""
    def proxy(port: int, grpc: bool = False) -> Dict[str, Any]:
        handler: Dict[str, Any] = {"handler": "reverse_proxy", "flush_interval": -1, "upstreams": [{"dial": f"{ip}:{port}"}]}
        if grpc:
            handler["transport"] = {"protocol": "http", "versions": ["h2c", "2"]}
        return handler

    branches: List[Dict[str, Any]] = [{
        "match": [{"header": {"Content-Type": ["application/grpc*"]}}],
        "handle": [proxy(layout.SANDBOXD_GRPC_PORT, grpc=True)],
    }]
    for port in ports:  # reserved for hosted apps; empty in v1
        branches.append({"match": [{"header": {"X-Sandbox-Port": [str(int(port))]}}], "handle": [proxy(int(port))]})
    branches.append({"handle": [proxy(layout.SANDBOXD_REST_PORT)]})
    return {
        "@id": router_route_id(sandbox_id),
        "match": [{"header": {"X-Sandbox-Id": [sandbox_id]}}],
        "handle": [{"handler": "subroute", "routes": branches}],
    }


def upstream_proxy_url(url: Any, username: Any = None, password: Any = None) -> Optional[str]:
    """The proxy a server must leave through, checked, with its credentials in
    the URL the way the egress proxy takes them. None when none is set."""
    from urllib.parse import quote, urlsplit

    text = str(url or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password \
            or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SandboxDriverError(
            "The upstream proxy must look like http://proxy.example.com:3128 (http or https, a host, an optional "
            "port, nothing else). Give its user name and password in their own fields.", code="invalid_config",
        )
    if not re.match(r"^[A-Za-z0-9.-]+$", parts.hostname):
        raise SandboxDriverError("The upstream proxy's host name is not valid.", code="invalid_config")
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    user = str(username or "").strip()
    credentials = f"{quote(user, safe='')}:{quote(str(password or ''), safe='')}@" if user else ""
    return f"{parts.scheme}://{credentials}{host}"


def upstream_target(url: Optional[str]) -> Optional[tuple]:
    """``(scheme, host, port)`` of an outbound proxy URL."""
    from urllib.parse import urlsplit

    if not url:
        return None
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def needs_relay(url: Optional[str]) -> bool:
    """The forward-proxy plugin takes a plain-HTTP outbound proxy only on
    localhost. One on another host is reached through a local relay."""
    target = upstream_target(url)
    return bool(target) and target[0] == "http" and target[1] not in ("localhost", "127.0.0.1")


def route_upstream(url: Optional[str]) -> Optional[str]:
    """The outbound proxy as a sandbox's route names it: itself, or the local
    relay to it (with the same credentials)."""
    from urllib.parse import urlsplit

    if not url or not needs_relay(url):
        return url
    parts = urlsplit(url)
    credentials = parts.netloc.rsplit("@", 1)[0] + "@" if "@" in parts.netloc else ""
    return f"http://{credentials}127.0.0.1:{layout.UPSTREAM_RELAY_PORT}"


def upstream_relay_run(image: str, host: str, port: int, instance_id: str) -> List[str]:
    """A TCP relay in the egress proxy's network namespace: localhost there,
    the outbound proxy on the other side. No capabilities, read-only, nobody."""
    if not re.match(r"^[A-Za-z0-9.-]+$", str(host)):
        raise SandboxDriverError("The outbound proxy's host name is not valid.", code="invalid_config")
    return [
        "docker", "run", "-d", "--name", layout.UPSTREAM_CONTAINER, *labels(instance_id, role="upstream", upstream=f"{host}:{int(port)}"),
        "--network", f"container:{layout.EGRESS_CONTAINER}", "--restart", "unless-stopped",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--user", "65534:65534",
        "--entrypoint", "socat", image,
        f"TCP-LISTEN:{layout.UPSTREAM_RELAY_PORT},bind=127.0.0.1,fork,reuseaddr", f"TCP:{host}:{int(port)}",
    ]


@dataclass(frozen=True)
class EgressOptions:
    """What is the same for every sandbox on one server."""

    # The proxy this server must go through to reach the internet, with any
    # credentials in the URL: "http://user:password@proxy.corp:3128".
    upstream: Optional[str] = None
    # Addresses no sandbox may ever reach, whatever an environment allows:
    # the server's own, BoW's, the sandbox network.
    never: Sequence[str] = ()


# Never reachable, under any policy and whatever an environment's internal
# networks say: loopback, link-local (which holds the cloud metadata address),
# "this network", and their IPv6 equivalents.
ALWAYS_DENIED_RANGES = ["127.0.0.0/8", "169.254.0.0/16", "0.0.0.0/8", "::1/128", "fe80::/10"]


def internal_network(value: Any) -> str:
    """One internal range an environment may reach, checked and normalised.
    Never one that covers what must stay unreachable."""
    try:
        network = ipaddress.ip_network(str(value).strip(), strict=False)
    except ValueError as exc:
        raise SandboxDriverError(f"'{value}' is not an address range such as 10.20.0.0/16 or 10.20.30.40/32.", code="invalid_config") from exc
    if network.prefixlen < (8 if network.version == 4 else 32):
        raise SandboxDriverError(f"{network} is too wide. Name the internal network itself, /8 or narrower.", code="invalid_config")
    for forbidden in ALWAYS_DENIED_RANGES:
        other = ipaddress.ip_network(forbidden)
        if other.version == network.version and network.overlaps(other):
            raise SandboxDriverError(
                f"{network} covers {forbidden}, which sandboxes may never reach (loopback and the cloud metadata address).",
                code="invalid_config",
            )
    return str(network)


def egress_route(sandbox_id: str, ip: str, policy: str, domains: Sequence[str], *,
                 internal: Sequence[str] = (), options: Optional[EgressOptions] = None) -> Optional[Dict[str, Any]]:
    """What a sandbox may reach, keyed by its address on the sandbox network.

    The rules are tried in order and the first that matches decides:

    1. never: loopback, link-local and metadata, the server's own addresses,
       BoW's address, the sandbox network;
    2. the internal ranges its environment allows (``internal``);
    3. every other private range: refused;
    4. the policy: ``none`` nothing, ``registries`` and ``allowlist`` the
       listed domains, ``full`` everything public.

    With no internal range and policy ``none`` there is no route at all, so
    the proxy's default (403) applies.
    """
    options = options or EgressOptions()
    internal = [internal_network(entry) for entry in internal]
    if policy == POLICY_NONE and not internal:
        return None
    acl: List[Dict[str, Any]] = [{"subjects": list(dict.fromkeys([*ALWAYS_DENIED_RANGES, *options.never]))}]
    if internal:
        acl.append({"subjects": internal, "allow": True})
    acl.append({"subjects": list(PROXY_DENIED_RANGES)})
    if policy == POLICY_FULL:
        acl.append({"subjects": ["all"], "allow": True})
    elif policy in (POLICY_REGISTRIES, POLICY_ALLOWLIST):
        subjects = [d for d in dict.fromkeys(str(x).strip().lower() for x in domains) if d]
        if subjects:
            acl.append({"subjects": subjects, "allow": True})
        acl.append({"subjects": ["all"]})
    elif policy == POLICY_NONE:
        acl.append({"subjects": ["all"]})
    else:
        raise SandboxDriverError(f"Unknown network policy: {policy}", code="invalid_config")
    handler: Dict[str, Any] = {"handler": "forward_proxy", "hide_ip": True, "hide_via": True, "acl": acl}
    if options.upstream:
        handler["upstream"] = route_upstream(options.upstream)
    return {
        "@id": egress_route_id(sandbox_id),
        "match": [{"remote_ip": {"ranges": [ip]}}],
        "handle": [handler],
    }


# ── reading what the host reports ────────────────────────────────────────


def split_admin_response(output: str) -> tuple:
    """(status code, body) from an ``admin_call``."""
    body, _, status = output.rpartition("\n")
    try:
        return int(status.strip()), body
    except ValueError:
        return 0, output


def parse_egress_log(lines: Iterable[str], ip: str, since: Optional[datetime] = None) -> List[EgressRecord]:
    """Aggregate the proxy's access log for one sandbox address into domains reached and refused."""
    records: Dict[tuple, EgressRecord] = {}
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("logger") != "http.log.access.egress":
            continue
        request = entry.get("request") or {}
        if request.get("remote_ip") != ip:
            continue
        at = datetime.utcfromtimestamp(float(entry.get("ts") or 0))
        if since is not None and at < since:
            continue
        host = str(request.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if not host:
            continue
        decision = "allowed" if int(entry.get("status") or 0) < 400 else "refused"
        key = (host, decision)
        if key in records:
            records[key].count += 1
            records[key].last_at = max(records[key].last_at, at)
            records[key].first_at = min(records[key].first_at, at)
        else:
            records[key] = EgressRecord(host, decision, 1, at, at)
    return list(records.values())


def describe_docker(info: Mapping[str, Any], version_text: str) -> Dict[str, Any]:
    """What ``docker info`` says about whether this setup is supported, and why not."""
    problems: List[str] = []
    if "podman" in (version_text or "").lower():
        problems.append("This server runs Podman, not Docker. Only Docker is supported.")
    security = [str(option) for option in (info.get("SecurityOptions") or [])]
    if any("rootless" in option for option in security):
        problems.append("Docker runs in rootless mode on this server, which is not supported.")
    firewall = ((info.get("FirewallBackend") or {}).get("Driver") or "").lower()
    if firewall and firewall != "iptables":
        problems.append(
            f"Docker uses the '{firewall}' firewall backend on this server. Only Docker's default iptables "
            "backend is supported."
        )
    runtimes = sorted((info.get("Runtimes") or {}).keys())
    return {
        "docker_version": info.get("ServerVersion"),
        "storage_driver": info.get("Driver"),
        "firewall_backend": firewall or None,
        "cgroup_version": info.get("CgroupVersion"),
        "runtimes": runtimes,
        "strong_runtime_registered": layout.RUNTIME_STRONG in runtimes,
        "cpus": info.get("NCPU"),
        "memory_bytes": info.get("MemTotal"),
        "problems": problems,
    }
