"""The router's published port is part of how its container was started, not
of its configuration files. A repair after ``sandbox_port`` changed must start
it again on the new port instead of keeping the one bound to the old port."""
import asyncio
import json
from types import SimpleNamespace

from app.services.sandbox.drivers.docker_ssh.bootstrap import Bootstrap
from app.services.sandbox.drivers.docker_ssh.host import Host


class _Result(SimpleNamespace):
    pass


def _host_with_bindings(bindings):
    host = object.__new__(Host)

    async def docker(*args, check=True):
        assert args[0] == "inspect"
        if bindings is None:
            return _Result(ok=False, stdout="")
        return _Result(ok=True, stdout=json.dumps(bindings) + "\n")
    host.docker = docker
    return host


def test_publishes_reads_the_binding_from_docker():
    host = _host_with_bindings({"8443/tcp": [{"HostIp": "", "HostPort": "9443"}]})
    assert asyncio.run(host.publishes("router", 9443, 8443)) is True
    assert asyncio.run(host.publishes("router", 8443, 8443)) is False, "bound to the old port"
    assert asyncio.run(_host_with_bindings({}).publishes("router", 9443, 8443)) is False
    assert asyncio.run(_host_with_bindings(None).publishes("router", 9443, 8443)) is False, "no such container"


class _FakeHost:
    def __init__(self, base, bound_port):
        self.files = {"/dir/etc/base.json": json.dumps(base, sort_keys=True) + "\n"}
        self.bound_port = bound_port
        self.commands = []
        outer = self

        class _SSH:
            async def read_file(self, path):
                return outer.files.get(path)

            async def write_file(self, path, content, mode="644"):
                outer.files[path] = content

            async def run(self, argv, check=True):
                outer.commands.append(list(argv))
                return _Result(ok=True, stdout="")
        self.ssh = _SSH()

    async def runs_image(self, name, image):
        return True

    async def publishes(self, name, host_port, container_port):
        return self.bound_port == host_port

    async def docker(self, *args, check=True):
        self.commands.append(["docker", *args])
        return _Result(ok=True, stdout="")

    async def wait_admin(self, host_dir):
        return None


def _support(host, port):
    bootstrap = object.__new__(Bootstrap)
    bootstrap.host = host
    run_argv = ["docker", "run", "-p", f"{port}:8443", "img"]
    return asyncio.run(bootstrap._support("router", "/dir", {"a": 1}, run_argv, "img", published=(port, 8443)))


def test_a_router_on_the_right_port_is_kept():
    host = _FakeHost({"a": 1}, bound_port=8443)
    assert _support(host, 8443) is False and host.commands == []


def test_a_router_bound_to_the_old_port_is_started_again_on_the_new_one():
    host = _FakeHost({"a": 1}, bound_port=8443)
    assert _support(host, 9443) is True
    assert ["docker", "rm", "-f", "router"] in host.commands
    assert ["docker", "run", "-p", "9443:8443", "img"] in host.commands
