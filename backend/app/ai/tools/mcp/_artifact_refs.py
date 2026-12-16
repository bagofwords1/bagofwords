"""How the MCP tools name an artifact and its versions.

An artifact (a dashboard, deck or doc) is one ``Artifact`` row with a stable
id, and every save of it is a new ``ArtifactVersion`` row with its own id and a
version number. The MCP tools speak of the stable id as ``artifact_id`` and of
a saved state as ``version`` / ``version_id``:

- every tool that takes an artifact accepts either id (a version id from an
  older result keeps working) and resolves it with ``resolve_artifact``;
- every tool that returns an artifact returns ``artifact_ref``'s keys.

Edits always build on the newest version of the conversation, never on the
version a caller happened to name: naming an old version id used to fork from
it and silently drop the edits made since.
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import ArtifactVersion


@dataclass
class ResolvedArtifact:
    # The version the caller named (the latest one when they named the artifact).
    requested: ArtifactVersion
    # The newest completed version of this artifact in the same conversation.
    latest: ArtifactVersion

    @property
    def artifact_id(self) -> str:
        return str(self.latest.artifact_id)

    @property
    def named_older_version(self) -> bool:
        return str(self.requested.id) != str(self.latest.id)


def artifact_ref(version: ArtifactVersion) -> Dict[str, Any]:
    """The keys every MCP result uses to name an artifact version."""
    return {
        "artifact_id": str(version.artifact_id),
        "version": version.version,
        "version_id": str(version.id),
    }


async def _latest_in_conversation(db: AsyncSession, artifact_id: str, report_id: str) -> Optional[ArtifactVersion]:
    return (await db.execute(
        select(ArtifactVersion)
        .where(
            ArtifactVersion.artifact_id == artifact_id,
            ArtifactVersion.report_id == report_id,
            ArtifactVersion.deleted_at.is_(None),
            ArtifactVersion.status == "completed",
        )
        .order_by(ArtifactVersion.version.desc())
        .limit(1)
    )).scalar_one_or_none()


async def resolve_artifact(
    db: AsyncSession,
    ref: str,
    *,
    organization_id: str,
    report_id: Optional[str] = None,
    version: Optional[int] = None,
) -> Optional[ResolvedArtifact]:
    """Resolve an artifact id or a version id to its requested and latest versions.

    ``report_id`` limits the lookup to one conversation (the edit tools pass
    the caller-owned report they loaded); without it the version row's own
    report is used and the caller must check access to it. ``version`` picks a
    specific saved state of the artifact instead of the latest. Returns None
    when nothing matches, so a foreign id reads as a missing one.
    """
    if not ref:
        return None
    ref = str(ref)
    scope = [ArtifactVersion.organization_id == str(organization_id), ArtifactVersion.deleted_at.is_(None)]
    if report_id:
        scope.append(ArtifactVersion.report_id == str(report_id))

    named = (await db.execute(select(ArtifactVersion).where(ArtifactVersion.id == ref, *scope))).scalar_one_or_none()
    if named is None:
        # The stable artifact id: start from its newest version in scope.
        named = (await db.execute(
            select(ArtifactVersion)
            .where(ArtifactVersion.artifact_id == ref, *scope)
            .order_by(ArtifactVersion.version.desc())
            .limit(1)
        )).scalar_one_or_none()
    if named is None:
        return None

    latest = await _latest_in_conversation(db, str(named.artifact_id), str(named.report_id)) or named
    requested = named
    if version is not None:
        requested = (await db.execute(
            select(ArtifactVersion).where(
                ArtifactVersion.artifact_id == named.artifact_id,
                ArtifactVersion.report_id == named.report_id,
                ArtifactVersion.version == int(version),
                ArtifactVersion.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if requested is None:
            return None
    elif str(named.id) != ref:
        # Named by the stable id: that means "the artifact as it is now".
        requested = latest
    return ResolvedArtifact(requested=requested, latest=latest)
