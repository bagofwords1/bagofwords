"""The ``docker-ssh`` compute form. The admin UI renders it from these schemas."""
from __future__ import annotations

import ipaddress
import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

_HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_FINGERPRINT = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}=?$")


def _address(value: str) -> str:
    value = str(value).strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if not _HOSTNAME.match(value):
        raise ValueError("must be a hostname or an IP address")
    return value.lower()


class DockerSSHConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str = Field(title="Address", description="Hostname or IP address of the server.")
    ssh_port: int = Field(default=22, ge=1, le=65535, title="SSH port")
    ssh_user: str = Field(
        default="root", title="SSH user",
        description="root, or a user with passwordless sudo. Every command then runs through sudo -n.",
    )
    ssh_host_key_fingerprint: Optional[str] = Field(
        default=None, title="SSH host key fingerprint",
        description="Optional. SHA256 fingerprint of the server's host key. When empty, Test connection shows "
                    "the fingerprint for you to confirm once; it is pinned after that.",
    )
    ssh_public_key: Optional[str] = Field(
        default=None, title="SSH public key",
        description="The public key BoW connects with. Install it in the SSH user's authorized_keys.",
        json_schema_extra={"readOnly": True},
    )
    sandbox_port: int = Field(default=8443, ge=1, le=65535, title="Sandbox port",
                              description="The one port the server publishes for sandbox traffic.")
    bow_address: Optional[str] = Field(
        default=None, title="BoW address",
        description="Optional. When set, only this address may connect to the sandbox port.",
    )
    # ── this server's network ──
    upstream_proxy: Optional[str] = Field(
        default=None, title="Outbound proxy",
        description="Only if this server reaches the internet through your own proxy: its address, like "
                    "http://proxy.example.com:3128. Sandbox traffic that a network policy allows is sent through it.",
    )
    upstream_proxy_username: Optional[str] = Field(
        default=None, title="Outbound proxy user name", description="Leave empty if the proxy needs no login.",
    )
    ca_bundle: Optional[str] = Field(
        default=None, title="Extra CA certificates",
        description="Only if your network re-signs HTTPS traffic: the PEM certificates sandboxes should trust, "
                    "in addition to the server's own trusted roots.",
        json_schema_extra={"multiline": True},
    )
    no_proxy: Optional[str] = Field(
        default=None, title="Hosts sandboxes reach without the proxy",
        description="Comma separated, added to the sandbox's NO_PROXY. Rarely needed: sandboxes have no direct route out.",
    )
    images_preloaded: bool = Field(
        default=False, title="Images are preloaded (air-gapped)",
        description="Do not pull images during bootstrap; expect them to be loaded on the server already.",
    )

    _address = field_validator("address")(_address)

    @field_validator("upstream_proxy")
    @classmethod
    def _upstream_proxy(cls, value):
        if value in (None, ""):
            return None
        from app.services.sandbox.drivers.base import SandboxDriverError
        from app.services.sandbox.drivers.docker_ssh.commands import upstream_proxy_url

        try:
            return upstream_proxy_url(value)
        except SandboxDriverError as exc:
            raise ValueError(exc.message) from exc

    @field_validator("upstream_proxy_username", "no_proxy")
    @classmethod
    def _plain(cls, value):
        text = str(value or "").strip()
        if not text:
            return None
        if any(ch in text for ch in "\n\r\x00") or len(text) > 500:
            raise ValueError("must be a single line of at most 500 characters")
        return text

    @field_validator("ca_bundle")
    @classmethod
    def _ca_bundle(cls, value):
        text = str(value or "").strip()
        if not text:
            return None
        if "-----BEGIN CERTIFICATE-----" not in text or "-----END CERTIFICATE-----" not in text:
            raise ValueError("must be one or more certificates in PEM format (-----BEGIN CERTIFICATE-----)")
        if "PRIVATE KEY" in text:
            raise ValueError("must contain certificates only, never a private key")
        if len(text) > 400_000:
            raise ValueError("is too large (at most 400 KB)")
        return text + "\n"

    @field_validator("bow_address")
    @classmethod
    def _bow_address(cls, value):
        if value in (None, ""):
            return None
        try:
            return str(ipaddress.ip_network(str(value).strip(), strict=False)) if "/" in str(value) else str(ipaddress.ip_address(str(value).strip()))
        except ValueError as exc:
            raise ValueError("must be an IP address or a CIDR range") from exc

    @field_validator("ssh_user")
    @classmethod
    def _user(cls, value):
        value = str(value).strip()
        if not _USER.match(value):
            raise ValueError("is not a valid user name")
        return value

    @field_validator("ssh_host_key_fingerprint")
    @classmethod
    def _fingerprint(cls, value):
        if value in (None, ""):
            return None
        value = str(value).strip()
        if not _FINGERPRINT.match(value):
            raise ValueError("must look like SHA256:<base64>")
        return value.rstrip("=")


class DockerSSHCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ssh_private_key: Optional[str] = Field(
        default=None, title="SSH private key",
        description="Paste a private key, or leave empty and BoW generates a key pair and shows you the public key. "
                    "The private key is encrypted at rest and never shown again.",
        json_schema_extra={"secret": True, "multiline": True},
    )
    upstream_proxy_password: Optional[str] = Field(
        default=None, title="Outbound proxy password",
        description="Encrypted at rest and never shown again. It is written into the egress proxy's configuration on the server.",
        json_schema_extra={"secret": True},
    )
    one_time_password: Optional[str] = Field(
        default=None, title="One-time password",
        description="Optional. BoW logs in with it once to install its public key, then discards it. It is never stored.",
        json_schema_extra={"secret": True, "transient": True},
    )
