"""Corporate networks: an outbound proxy, internal address ranges an
environment may reach, extra CA certificates. Command and configuration
templates only; the same paths are exercised on a real server in
docs/feedback-loops/agent-sandboxes-live-run.md."""
import pytest

from app.schemas.sandbox_schema import SandboxEnvironmentCreate
from app.services.sandbox.drivers.base import SandboxDriverError, SandboxSpec
from app.services.sandbox.drivers.docker_ssh import commands, layout
from app.services.sandbox.drivers.docker_ssh.schemas import DockerSSHConfig

TOKEN = "a" * 64
ADDR = layout.addresses()


def _route(policy, domains=(), **kw):
    return commands.egress_route("sbx1", "10.213.77.10", policy, domains, **kw)


def _acl(route):
    return [(tuple(rule["subjects"]), bool(rule.get("allow"))) for rule in route["handle"][0]["acl"]]


# ── what a sandbox may reach ──


def test_without_internal_networks_the_rules_are_what_they_always_were():
    assert _route("none") is None, "no network, no route at all"
    full = _acl(_route("full"))
    assert full[0][1] is False and "169.254.0.0/16" in full[0][0] and "127.0.0.0/8" in full[0][0]
    assert full[1] == (tuple(commands.PROXY_DENIED_RANGES), False), "every private range is refused"
    assert full[-1] == (("all",), True)
    listed = _acl(_route("registries", ["pypi.org"]))
    assert listed[-2:] == [(("pypi.org",), True), (("all",), False)]


def test_an_allowed_internal_range_comes_after_the_never_list_and_before_the_private_ranges():
    acl = _acl(_route("registries", ["pypi.org"], internal=["10.50.0.0/16", "10.20.30.40"],
                      options=commands.EgressOptions(never=("172.31.4.63/32", "10.213.77.0/24"))))
    never, internal, private = acl[0], acl[1], acl[2]
    assert never[1] is False and {"169.254.0.0/16", "172.31.4.63/32", "10.213.77.0/24"} <= set(never[0]), \
        "metadata, the server itself and the sandbox network stay out of reach whatever is allowed"
    assert internal == (("10.50.0.0/16", "10.20.30.40/32"), True)
    assert private == (tuple(commands.PROXY_DENIED_RANGES), False)
    assert acl[-2:] == [(("pypi.org",), True), (("all",), False)]


def test_no_internet_plus_an_internal_network_is_a_policy_of_its_own():
    acl = _acl(_route("none", internal=["10.50.0.0/16"]))
    assert acl[1] == (("10.50.0.0/16",), True) and acl[-1] == (("all",), False), "the mirror and nothing else"


@pytest.mark.parametrize("bad", ["0.0.0.0/0", "10.0.0.0/7", "169.254.169.254", "169.254.0.0/16", "127.0.0.1", "not-a-range", "::/0", "fe80::1"])
def test_ranges_that_are_too_wide_or_cover_what_must_stay_closed_are_refused(bad):
    with pytest.raises(SandboxDriverError):
        commands.internal_network(bad)
    with pytest.raises(ValueError):
        SandboxEnvironmentCreate(name="x", image="img", internal_networks=[bad])


def test_an_environment_normalises_its_internal_networks():
    env = SandboxEnvironmentCreate(name="x", image="img", internal_networks=["10.20.30.40", "10.50.1.7/16", "10.20.30.40/32"])
    assert env.internal_networks == ["10.20.30.40/32", "10.50.0.0/16"]


# ── the outbound proxy ──


def test_the_outbound_proxy_is_on_every_sandboxes_route_with_its_credentials():
    url = commands.upstream_proxy_url("http://proxy.corp.example:3128/", "svc bow", "p@ss:w/rd")
    assert url == "http://svc%20bow:p%40ss%3Aw%2Frd@proxy.corp.example:3128"
    route = _route("full", options=commands.EgressOptions(upstream=url))
    assert route["handle"][0]["upstream"] == f"http://svc%20bow:p%40ss%3Aw%2Frd@127.0.0.1:{layout.UPSTREAM_RELAY_PORT}", \
        "a plain-HTTP proxy on another host is reached through the local relay, with its credentials"
    assert "upstream" not in _route("full")["handle"][0]
    assert commands.upstream_proxy_url("") is None and commands.upstream_proxy_url(None) is None


@pytest.mark.parametrize("bad", ["proxy.corp:3128", "socks5://proxy:1080", "http://user:pw@proxy:3128", "http://proxy:3128/path",
                                 "http://pro xy:3128", "http://proxy:3128?x=1", "ftp://proxy"])
def test_a_malformed_proxy_address_is_refused_when_the_compute_is_saved(bad):
    with pytest.raises(SandboxDriverError):
        commands.upstream_proxy_url(bad)
    with pytest.raises(ValueError):
        DockerSSHConfig(address="srv.example.com", upstream_proxy=bad)


# ── what the sandbox is told ──


def _spec(**kw):
    return SandboxSpec(sandbox_id="sbx1", image="python:3.12-slim", token_sha256=TOKEN, **kw)


def test_a_sandbox_gets_the_proxy_when_it_may_reach_anything_at_all():
    assert "HTTPS_PROXY" not in commands.sandbox_environment(_spec(), ADDR)
    only_internal = commands.sandbox_environment(_spec(internal_networks=["10.50.0.0/16"]), ADDR)
    assert only_internal["HTTPS_PROXY"].startswith("http://") and only_internal["NO_PROXY"] == "localhost,127.0.0.1"
    extra = commands.sandbox_environment(_spec(network_policy="full"), ADDR, no_proxy=[" mirror.corp ", "", "10.50.0.0/16"])
    assert extra["NO_PROXY"] == extra["no_proxy"] == "localhost,127.0.0.1,mirror.corp,10.50.0.0/16"


def test_the_environments_own_variables_cannot_replace_the_proxy():
    env = commands.sandbox_environment(_spec(network_policy="full", env={"HTTPS_PROXY": "http://elsewhere:1", "KEEP": "1"}), ADDR)
    assert env["HTTPS_PROXY"] != "http://elsewhere:1" and env["KEEP"] == "1"


def test_extra_ca_certificates_are_mounted_and_named_to_the_tools_that_need_them():
    env = commands.sandbox_environment(_spec(network_policy="full"), ADDR, ca_bundle=True)
    for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT", "NODE_EXTRA_CA_CERTS", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO"):
        assert env[name] == "/etc/bow/ca-bundle.crt"
    assert "SSL_CERT_FILE" not in commands.sandbox_environment(_spec(network_policy="full"), ADDR)
    run = commands.sandbox_run(_spec(), ip="10.213.77.10", runtime="runc", instance_id="i", env_file_path="/x.env", ca_bundle=True)
    assert f"{layout.CA_BUNDLE}:/etc/bow/ca-bundle.crt:ro" in run
    plain = commands.sandbox_run(_spec(), ip="10.213.77.10", runtime="runc", instance_id="i", env_file_path="/x.env")
    assert not any("ca-bundle" in part for part in plain)
    write = commands.ca_bundle_write(layout.CA_BUNDLE)
    assert write[:2] == ["sh", "-c"] and "/etc/ssl/certs/ca-certificates.crt" in write[2] and write[-1] == layout.CA_BUNDLE, \
        "the server's own roots first, then the operator's, read from standard input"


PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"


def test_the_ca_field_takes_certificates_only():
    assert DockerSSHConfig(address="srv.example.com", ca_bundle=PEM).ca_bundle.strip() == PEM
    assert DockerSSHConfig(address="srv.example.com", ca_bundle="  ").ca_bundle is None
    for bad in ("just text", PEM + "\n-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----"):
        with pytest.raises(ValueError):
            DockerSSHConfig(address="srv.example.com", ca_bundle=bad)


# ── a plain-HTTP outbound proxy on another host, and the firewall ──


def test_a_plain_http_proxy_on_another_host_is_reached_through_a_local_relay():
    url = commands.upstream_proxy_url("http://proxy.corp.example:3128", "svc", "pw")
    assert commands.needs_relay(url) and commands.upstream_target(url) == ("http", "proxy.corp.example", 3128)
    assert commands.route_upstream(url) == f"http://svc:pw@127.0.0.1:{layout.UPSTREAM_RELAY_PORT}", "same credentials, local address"
    assert _route("full", options=commands.EgressOptions(upstream=url))["handle"][0]["upstream"].endswith(f"@127.0.0.1:{layout.UPSTREAM_RELAY_PORT}")

    secure = commands.upstream_proxy_url("https://proxy.corp.example")
    assert not commands.needs_relay(secure) and commands.route_upstream(secure) == secure
    assert commands.upstream_target(secure) == ("https", "proxy.corp.example", 443)
    assert not commands.needs_relay("http://localhost:3128")

    run = commands.upstream_relay_run("bagofwords/sandbox-caddy:1", "proxy.corp.example", 3128, "inst")
    assert run[-2:] == [f"TCP-LISTEN:{layout.UPSTREAM_RELAY_PORT},bind=127.0.0.1,fork,reuseaddr", "TCP:proxy.corp.example:3128"]
    assert f"container:{layout.EGRESS_CONTAINER}" in run and "ALL" in run and "--read-only" in run
    with pytest.raises(SandboxDriverError):
        commands.upstream_relay_run("img", "proxy;reboot", 3128, "inst")


def test_the_firewall_lets_only_the_egress_proxy_reach_the_private_ranges_it_was_told_about():
    env = commands.firewall_env(ADDR, bow_address=None, full_ips=[], egress_allow=["10.50.0.0/16", "10.20.30.40", "10.50.0.0/16"])
    assert 'EGRESS_ALLOW="10.20.30.40/32 10.50.0.0/16"\n' in env
    assert 'EGRESS_ALLOW=""\n' in commands.firewall_env(ADDR, bow_address=None, full_ips=[])
    with pytest.raises(SandboxDriverError):
        commands.firewall_env(ADDR, bow_address=None, full_ips=[], egress_allow=['10.0.0.1"; reboot; "'])

    script = open(layout.__file__.rsplit("/backend/", 1)[0] + "/deploy/sandbox/firewall/apply.sh").read()
    allow = script.index('for net in $EGRESS_ALLOW; do echo "-A BOW-SBX-FWD -i $B -s $EGRESS_IP -d $net -j ACCEPT"')
    drop = script.index('for net in $PRIVATE; do echo "-A BOW-SBX-FWD -i $B -d $net -j DROP"')
    assert allow < drop, "the exception for the proxy comes before the rule that drops private ranges"
