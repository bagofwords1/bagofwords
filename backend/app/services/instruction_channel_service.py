"""The channels an instruction can be scoped to (``applicable_channels``).

A value is one of:

* a channel key — ``app``, ``slack``, ``whatsapp``, ... — every conversation on
  that channel, whichever connection it arrives on;
* ``<channel>:<platform id>`` — only the conversations of one connection of
  that channel, e.g. one of several WhatsApp numbers;
* ``connected_app:<id>`` — one connected application.

``channel_targets`` is what the picker offers; ``validate_instruction_channels``
is what a save accepts. Matching a conversation against the stored values is
``InstructionContextBuilder._passes_mode_channel``.
"""
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.external_platform import ExternalPlatform, platform_channel
from app.models.instruction import Instruction
from app.models.instruction_version import InstructionVersion
from app.services import connected_application_service


def _channel_catalog() -> List[dict]:
    """The agent channels plus the two surfaces that are not switched per agent."""
    from app.services.data_source_service import DataSourceService

    return [
        {"key": "app", "name": "Web app"},
        *DataSourceService.CHANNEL_CATALOG,
        {"key": "excel", "name": "Excel"},
    ]


# Channels without per-connection targets: 'mcp' and 'excel' rows are
# placeholders the server creates for itself, not something an admin connected.
_NO_INSTANCES = {"app", "mcp", "excel"}


def _instance(channel: str, platform: ExternalPlatform) -> dict:
    """One connection, with what tells it apart from its siblings: the admin's
    name for it and, for a phone number, the number itself (``detail``)."""
    config = platform.platform_config or {}
    name = config.get("name") or config.get("verified_name") or config.get("team_name")
    number = config.get("display_phone_number")
    return {"value": platform_channel(channel, platform.id), "name": name or number,
            "detail": number if name else None, "enabled": bool(platform.is_active)}


async def channel_targets(db: AsyncSession, organization_id: str) -> List[dict]:
    """Every channel, each with the org's connections of it (oldest first).
    Paused connections are listed (flagged) so an existing scope stays visible.
    Names only: no credentials or other settings of the connection."""
    platforms = (await db.execute(
        select(ExternalPlatform)
        .where(ExternalPlatform.organization_id == str(organization_id))
        .order_by(ExternalPlatform.created_at.asc(), ExternalPlatform.id)
    )).scalars().all()
    targets = []
    for channel in _channel_catalog():
        key = channel["key"]
        instances = [] if key in _NO_INSTANCES else [
            _instance(key, p) for p in platforms if p.platform_type == key
        ]
        targets.append({**channel, "instances": instances})
    return targets


async def _stored_channels(db: AsyncSession, instruction_id: str) -> set:
    """Every channel value this instruction holds, live or in any version (an
    edit waiting for review is a version the row doesn't show yet)."""
    rows = [
        *(await db.execute(select(Instruction.applicable_channels).where(
            Instruction.id == str(instruction_id)))).scalars().all(),
        *(await db.execute(select(InstructionVersion.applicable_channels).where(
            InstructionVersion.instruction_id == str(instruction_id)))).scalars().all(),
    ]
    return {c for channels in rows for c in (channels or [])}


async def validate_instruction_channels(
    db: AsyncSession, organization_id: str, channels: Optional[list], instruction_id: Optional[str] = None,
) -> Optional[list]:
    """Check the values naming one application or one connection; returns the
    list to store.

    A connection must be this organization's. One that is gone is accepted only
    if the instruction already lists it, and is then kept rather than dropped:
    an empty list means "every channel", so dropping the last value would
    silently widen a rule written for a single number.
    """
    channels = await connected_application_service.validate_instruction_channels(db, organization_id, channels)
    if not channels:
        return channels
    keys = {c["key"] for c in _channel_catalog()} - _NO_INSTANCES
    wanted = {c for c in channels if isinstance(c, str) and ":" in c and c.split(":", 1)[0] in keys}
    if not wanted:
        return channels
    rows = (await db.execute(select(ExternalPlatform.platform_type, ExternalPlatform.id).where(
        ExternalPlatform.organization_id == str(organization_id),
        ExternalPlatform.id.in_([c.split(":", 1)[1] for c in wanted]),
    ))).all()
    unknown = wanted - {platform_channel(r[0], r[1]) for r in rows}
    if unknown and instruction_id:
        unknown -= await _stored_channels(db, instruction_id)
    if unknown:
        raise AppError.bad_request(ErrorCode.INSTRUCTION_CHANNELS_INVALID,
                                   "Select channels connected to this organization")
    return channels
