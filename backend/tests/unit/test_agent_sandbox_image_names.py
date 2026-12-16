"""The images BoW asks a sandbox host for do not follow the BoW version, so a
connected server keeps one name across upgrades."""
import pytest

from app.services.sandbox import environments
from app.services.sandbox.drivers.docker_ssh import layout
from app.settings.config import settings

IMAGES = [
    ("BOW_SANDBOX_IMAGE", environments.builtin_image, "bagofwords/sandbox:latest"),
    ("BOW_SANDBOX_CADDY_IMAGE", layout.caddy_image, "bagofwords/sandbox-caddy:latest"),
    ("BOW_SANDBOX_FIREWALL_IMAGE", layout.firewall_image, "bagofwords/sandbox-firewall:latest"),
    ("BOW_SANDBOX_TOOLS_IMAGE", layout.tools_image, "bagofwords/sandbox-tools:latest"),
]


@pytest.mark.parametrize("variable,image,expected", IMAGES)
@pytest.mark.parametrize("version", ["0.0.642", "v7.1.0", ""])
def test_the_default_is_latest_whatever_the_bow_version(monkeypatch, variable, image, expected, version):
    monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(settings, "PROJECT_VERSION", version, raising=False)
    assert image() == expected


@pytest.mark.parametrize("variable,image,expected", IMAGES)
def test_the_variable_replaces_the_whole_reference(monkeypatch, variable, image, expected):
    monkeypatch.setenv(variable, "  registry.example.com/bow/custom:1.2.3  ")
    assert image() == "registry.example.com/bow/custom:1.2.3"
    monkeypatch.setenv(variable, "   ")
    assert image() == expected
