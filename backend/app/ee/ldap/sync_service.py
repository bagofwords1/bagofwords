# LDAP Group Sync Service
# Licensed under the BOW Enterprise License
# See backend/app/ee/LICENSE for details

import logging
import asyncio
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, update

from app.models.group import Group
from app.models.group_membership import GroupMembership
from app.models.user import User
from app.models.membership import Membership
from app.ee.ldap.connection import LDAPConnectionManager, LDAPAdmissionError
from app.models.organization import Organization
from app.ee.ldap.schemas import SyncResult, LDAPSyncPreview, LDAPGroupPreview
from app.settings.bow_config import LDAPConfig

logger = logging.getLogger(__name__)

PROVIDER_NAME = "ldap"


class LDAPGroupSyncService:

    def __init__(self, config: LDAPConfig):
        self.config = config
        self.connection = LDAPConnectionManager(config)

    async def sync_groups(self, db: AsyncSession, organization_id: str) -> SyncResult:
        try:
            return await self._sync_groups(db, organization_id)
        except Exception as exc:
            await db.rollback()
            return SyncResult(timestamp=datetime.now(timezone.utc),
                              errors=[f"Directory synchronization rejected: {type(exc).__name__}"])

    async def _sync_groups(self, db: AsyncSession, organization_id: str) -> SyncResult:
        """
        Full sync of LDAP groups into the application.

        Algorithm:
        1. Fetch all LDAP groups and users
        2. Build DN→email lookup
        3. Match LDAP groups to existing Group records by external_id
        4. Create/update groups, diff memberships
        5. Mark removed LDAP groups as deleted
        """
        result = SyncResult(timestamp=datetime.now(timezone.utc))
        if not self.config.organization_id or str(organization_id) != self.config.organization_id:
            result.errors.append("Directory organization scope mismatch")
            return result

        # Acquire the DB write/row lock BEFORE fetching the snapshot, including
        # SQLite (SELECT FOR UPDATE alone is ignored there). All workers/manual
        # and scheduled callers serialize on the configured organization.
        await db.execute(update(Organization).where(Organization.id == organization_id)
                         .values(name=Organization.name))

        try:
            ldap_groups = await asyncio.to_thread(self.connection.search_groups)
            ldap_users = await asyncio.to_thread(self.connection.search_users)
        except Exception as e:
            result.errors.append(f"LDAP search failed: {type(e).__name__}")
            logger.error("LDAP snapshot rejected: %s", type(e).__name__)
            await db.rollback()
            return result

        # Build DN→email map for member resolution
        dn_to_email: Dict[str, str] = {u["dn"]: u["email"] for u in ldap_users}

        # Build email→user_id map for ALL app users (not just org members)
        # so we can auto-create Membership when a user appears in an LDAP group
        email_to_user_id = await self._get_all_user_map(db)

        # Track which users are in at least one LDAP group (for removal logic)
        users_in_any_ldap_group: Set[str] = set()

        # Get existing LDAP-synced groups for this org
        existing_groups = await self._get_ldap_groups(db, organization_id)
        existing_by_dn: Dict[str, Group] = {g.external_id: g for g in existing_groups if g.external_id}

        seen_dns: Set[str] = set()
        # Group-membership additions are applied after every removal (below), so
        # a member moving between groups frees a seat before taking one and the
        # seat caps see the sync's net effect.
        pending_adds: list = []

        for ldap_group in ldap_groups:
            group_dn = ldap_group["dn"]
            group_name = ldap_group["name"]
            seen_dns.add(group_dn)

            # Resolve LDAP members to app user IDs
            target_user_ids = self._resolve_members(
                ldap_group["members"], dn_to_email, email_to_user_id, result
            )
            users_in_any_ldap_group.update(target_user_ids)

            # Ensure all target users have an org Membership
            await self._ensure_org_memberships(db, organization_id, target_user_ids, result)

            if group_dn in existing_by_dn:
                # Update existing group
                group = existing_by_dn[group_dn]
                if group.name != group_name:
                    group.name = group_name
                    result.groups_updated += 1

                await self._sync_memberships(db, group, target_user_ids, result, pending_adds)
            else:
                # Create new group
                group = Group(
                    organization_id=organization_id,
                    name=group_name,
                    external_id=group_dn,
                    external_provider=PROVIDER_NAME,
                )
                db.add(group)
                await db.flush()
                result.groups_created += 1

                await self._sync_memberships(db, group, target_user_ids, result, pending_adds)

        # Remove groups no longer in LDAP
        for dn, group in existing_by_dn.items():
            if dn not in seen_dns:
                group.deleted_at = datetime.utcnow()
                result.groups_removed += 1

        # Now the additions. One that would make a member a Builder past the
        # license's Builder cap is skipped (the member keeps everything else).
        from app.core.seats import add_group_member_within_seats
        for group, user_id in pending_adds:
            if await add_group_member_within_seats(
                db, organization_id, GroupMembership(group_id=group.id, user_id=user_id),
            ):
                result.memberships_added += 1
            else:
                result.seat_limit_skipped += 1
                logger.warning(
                    "LDAP sync: not adding user %s to group %s in org %s — it would exceed "
                    "the license seat limit", user_id, group.id, organization_id,
                )

        directory = {email_to_user_id.get(u["email"]): u.get("policy_attributes", {}) for u in ldap_users}
        for membership in (await db.scalars(select(Membership).where(
                Membership.organization_id == str(organization_id),
                Membership.directory_provider == self.connection.provider_id,
                Membership.deleted_at.is_(None)))).all():
            membership.profile_attributes = directory.get(str(membership.user_id), {})
            membership.profile_verified_at = datetime.utcnow()

        # Deactivate org membership for users removed from ALL LDAP groups
        await self._cleanup_org_memberships(
            db, organization_id, users_in_any_ldap_group
        )

        await db.commit()
        logger.info(
            f"LDAP sync completed for org {organization_id}: "
            f"created={result.groups_created} updated={result.groups_updated} "
            f"removed={result.groups_removed} memberships_added={result.memberships_added} "
            f"memberships_removed={result.memberships_removed}"
        )
        return result

    async def preview_sync(self, db: AsyncSession, organization_id: str) -> LDAPSyncPreview:
        """Dry-run: compute what a sync would change without writing."""
        if not self.config.organization_id or str(organization_id) != self.config.organization_id:
            raise ValueError("Directory organization scope mismatch")
        ldap_groups = await asyncio.to_thread(self.connection.search_groups)
        ldap_users = await asyncio.to_thread(self.connection.search_users)

        dn_to_email: Dict[str, str] = {u["dn"]: u["email"] for u in ldap_users}
        email_to_user_id = await self._get_all_user_map(db)

        existing_groups = await self._get_ldap_groups(db, organization_id)
        existing_by_dn: Dict[str, Group] = {g.external_id: g for g in existing_groups if g.external_id}

        preview = LDAPSyncPreview()
        seen_dns: Set[str] = set()

        for ldap_group in ldap_groups:
            group_dn = ldap_group["dn"]
            seen_dns.add(group_dn)

            target_user_ids = set()
            for member_ref in ldap_group["members"]:
                email = dn_to_email.get(member_ref) if self.config.group_member_format == "dn" else None
                if email and email in email_to_user_id:
                    target_user_ids.add(email_to_user_id[email])

            exists = group_dn in existing_by_dn
            to_add = 0
            to_remove = 0

            if exists:
                group = existing_by_dn[group_dn]
                current_ids = await self._get_current_member_ids(db, str(group.id))
                to_add = len(target_user_ids - current_ids)
                to_remove = len(current_ids - target_user_ids)
                if to_add or to_remove or group.name != ldap_group["name"]:
                    preview.groups_to_update += 1
            else:
                preview.groups_to_create += 1
                to_add = len(target_user_ids)

            preview.total_membership_changes += to_add + to_remove
            preview.groups.append(LDAPGroupPreview(
                dn=group_dn,
                name=ldap_group["name"],
                member_count=len(ldap_group["members"]),
                exists_in_app=exists,
                members_to_add=to_add,
                members_to_remove=to_remove,
            ))

        # Groups to remove
        for dn in existing_by_dn:
            if dn not in seen_dns:
                preview.groups_to_remove += 1

        return preview

    def _resolve_members(
        self,
        member_refs: List[str],
        dn_to_email: Dict[str, str],
        email_to_user_id: Dict[str, str],
        result: SyncResult,
    ) -> Set[str]:
        """Resolve LDAP member references to app user IDs."""
        user_ids: Set[str] = set()
        for ref in member_refs:
            if self.config.group_member_format == "dn":
                email = dn_to_email.get(ref)
            else:
                # memberUid format — ref is the uid, try as email
                email = ref

            if not email:
                result.users_not_found += 1
                continue

            user_id = email_to_user_id.get(email.lower())
            if user_id:
                user_ids.add(user_id)
            else:
                result.users_not_found += 1
        return user_ids

    async def _sync_memberships(
        self,
        db: AsyncSession,
        group: Group,
        target_user_ids: Set[str],
        result: SyncResult,
        pending_adds: list,
    ) -> None:
        """Remove GroupMembership rows not in the target set now; queue the
        additions on ``pending_adds`` (applied after every removal)."""
        current_ids = await self._get_current_member_ids(db, str(group.id))

        to_add = target_user_ids - current_ids
        to_remove = current_ids - target_user_ids

        for user_id in sorted(to_add):
            pending_adds.append((group, user_id))

        if to_remove:
            stmt = select(GroupMembership).where(
                GroupMembership.group_id == group.id,
                GroupMembership.user_id.in_(to_remove),
            )
            rows = (await db.execute(stmt)).scalars().all()
            for row in rows:
                await db.delete(row)
                result.memberships_removed += 1

    async def _get_current_member_ids(self, db: AsyncSession, group_id: str) -> Set[str]:
        stmt = select(GroupMembership.user_id).where(GroupMembership.group_id == group_id)
        rows = (await db.execute(stmt)).scalars().all()
        return set(rows)

    async def _get_all_user_map(self, db: AsyncSession) -> Dict[str, str]:
        """Build email→user_id map for ALL app users (regardless of org)."""
        rows = (await db.execute(select(User).where(User.ldap_subject.isnot(None), User.is_active.is_(True)))).scalars().all()
        mapped = {}
        for user in rows:
            identity = user.ldap_identity or {}
            if identity.get("provider") != self.connection.provider_id:
                continue
            # A reused email or DN never transfers another object's grants.
            try:
                fresh = await asyncio.to_thread(self.connection.read_identity, identity["dn"])
            except LDAPAdmissionError:
                continue
            if fresh["guid"] == identity.get("guid") and fresh["sid_hex"] == identity.get("sid_hex"):
                mapped[fresh["email"].lower()] = str(user.id)
        return mapped

    async def _ensure_org_memberships(
        self,
        db: AsyncSession,
        organization_id: str,
        user_ids: Set[str],
        result: Optional[SyncResult] = None,
    ) -> None:
        """Create Membership rows for users who are in LDAP groups but not yet in the org."""
        if not user_ids:
            return

        # Find which users already have a membership
        stmt = (
            select(Membership.user_id)
            .where(Membership.organization_id == organization_id)
            .where(Membership.user_id.in_(user_ids))
            .where(Membership.deleted_at.is_(None))
        )
        existing_ids = set((await db.execute(stmt)).scalars().all())

        # Candidates: users in LDAP groups but not yet bound to the org.
        candidates = sorted(user_ids - existing_ids)
        if not candidates:
            return

        from contextlib import nullcontext
        from app.core.seats import SeatLimitError, seat_checkpoint, seat_type_caps_set, seats_remaining
        from app.core.permission_resolver import (
            ensure_system_role_assignment, claim_pending_invite, insert_membership_if_absent,
        )
        from app.core.user_lifecycle import reactivate_user_for_membership
        from app.models.user import User

        # Batch-fetch the candidate users and the set of emails that have an open
        # invite in this org, so the loop issues no per-candidate lookups (a large
        # initial sync would otherwise be thousands of round-trips).
        users_by_id = {
            u.id: u for u in (await db.execute(
                select(User).where(User.id.in_(candidates))
            )).scalars().all()
        }
        invited_emails = {
            (e or "").strip().lower()
            for (e,) in (await db.execute(
                select(Membership.email).where(
                    Membership.organization_id == organization_id,
                    Membership.user_id.is_(None),
                    Membership.deleted_at.is_(None),
                    Membership.email.isnot(None),
                )
            )).all()
        }

        # Seat cap applies only to genuinely NEW memberships. Claiming an open
        # invite is seat-neutral (the invite already counts in count_org_memberships),
        # so claims must never be refused by the cap — otherwise an invited LDAP
        # user in a full org would be dropped (inconsistent with OIDC/SCIM).
        remaining = await seats_remaining(db, organization_id)
        default_role = None  # resolved once, on the first new membership
        created = 0
        skipped = 0
        for user_id in candidates:
            user = users_by_id.get(user_id)
            # Claim an open email invite rather than creating a second row that
            # invite acceptance would later duplicate (the invite + SSO duplicate).
            if user is not None and (user.email or "").strip().lower() in invited_emails:
                claimed = await claim_pending_invite(db, user, organization_id)
                if claimed is not None:
                    await reactivate_user_for_membership(db, str(user_id), organization_id)
                    logger.info(f"LDAP sync: claimed open invite as org membership for user {user_id} in org {organization_id}")
                    continue

            # Genuinely new member — enforce the seat cap here only.
            if remaining is not None and created >= remaining:
                skipped += 1
                continue

            # Shared race-safe insert: a concurrent create of the same (user, org)
            # loses the race (unique index) without poisoning the batch transaction.
            if default_role is None:
                from app.services.organization_settings_service import resolve_default_member_role
                default_role = await resolve_default_member_role(db, str(organization_id))
            # The new member's seat type follows the default role and any
            # groups they already belong to: keep the membership only if it
            # fits the Builder/Regular caps (skip + count it otherwise).
            try:
                async with (seat_checkpoint(db, organization_id) if seat_type_caps_set() else nullcontext()):
                    _, was_created = await insert_membership_if_absent(db, Membership(
                        user_id=user_id,
                        organization_id=organization_id,
                        role=default_role,
                        directory_provider=self.connection.provider_id,
                    ))
                    if was_created:
                        # Give the user a real RBAC assignment (not just the legacy string).
                        await ensure_system_role_assignment(db, organization_id, str(user_id), default_role)
            except SeatLimitError:
                skipped += 1
                continue
            if not was_created:
                logger.info(f"LDAP sync: membership already exists (race) for user {user_id} in org {organization_id}")
                continue
            created += 1
            # Regaining a membership restores a login closed by
            # app/core/user_lifecycle when the user's last one was removed.
            await reactivate_user_for_membership(db, str(user_id), organization_id)
            logger.info(f"LDAP sync: auto-created org membership for user {user_id} in org {organization_id}")

        if skipped and result is not None:
            result.seat_limit_skipped += skipped
        if skipped:
            logger.warning(
                "LDAP sync: %d new user(s) exceeded the license seat cap for org %s "
                "and were skipped (raise seats to add the rest)", skipped, organization_id,
            )

    async def _cleanup_org_memberships(
        self,
        db: AsyncSession,
        organization_id: str,
        users_still_in_ldap: Set[str],
    ) -> None:
        """
        Soft-delete org Membership for users who were LDAP-provisioned
        but are no longer in any LDAP group.

        Only removes memberships for users who are STILL in at least one
        LDAP-synced GroupMembership — i.e., users who were added by LDAP
        but have since been removed from all LDAP groups.
        """
        # Find all users who are in LDAP-synced groups for this org
        stmt = (
            select(GroupMembership.user_id)
            .join(Group, Group.id == GroupMembership.group_id)
            .where(Group.organization_id == organization_id)
            .where(Group.external_provider == PROVIDER_NAME)
            .where(Group.deleted_at.is_(None))
        )
        users_in_app_ldap_groups = set((await db.execute(stmt)).scalars().all())

        # Users who are in app LDAP groups but NOT in any LDAP group anymore
        # (they were just removed from all groups by _sync_memberships above,
        # but we need to check what's left after the sync)
        # Actually, after _sync_memberships ran, the GroupMembership rows are
        # already updated. So we find users with Membership who are NOT in
        # users_still_in_ldap and whose Membership was likely LDAP-created.
        # To be safe, only remove memberships where the user has NO remaining
        # GroupMemberships in any LDAP group for this org.

        # Re-query after sync to see who still has LDAP group memberships
        stmt = (
            select(GroupMembership.user_id.distinct())
            .join(Group, Group.id == GroupMembership.group_id)
            .where(Group.organization_id == organization_id)
            .where(Group.external_provider == PROVIDER_NAME)
            .where(Group.deleted_at.is_(None))
        )
        users_with_ldap_groups = set((await db.execute(stmt)).scalars().all())

        # Find memberships that should be removed:
        # users NOT in any LDAP group who also don't have a manually-created membership
        # We only remove memberships for users who WERE in LDAP groups before
        # (i.e., they exist in app LDAP groups table but no longer have any)
        # For safety, we check: user has org membership AND zero LDAP group memberships
        stmt = (
            select(Membership)
            .where(Membership.organization_id == organization_id)
            .where(Membership.directory_provider == self.connection.provider_id)
            .where(Membership.deleted_at.is_(None))
            .where(Membership.user_id.notin_(users_with_ldap_groups))
            .where(Membership.user_id.notin_(users_still_in_ldap))
        )
        # Only delete if user was originally LDAP-provisioned (no invite token, no email-based invite)
        orphan_memberships = (await db.execute(stmt)).scalars().all()

        # Never remove users who hold full_admin_access (RBAC-aware admin check)
        from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
        _admin_safe: list = []
        for m in orphan_memberships:
            if not m.user_id:
                _admin_safe.append(m)
                continue
            resolved = await resolve_permissions(db, str(m.user_id), str(organization_id))
            if FULL_ADMIN not in resolved.org_permissions:
                _admin_safe.append(m)
        orphan_memberships = _admin_safe

        for membership in orphan_memberships:
            # Extra safety: only remove if user has no non-LDAP groups in this org
            non_ldap_stmt = (
                select(GroupMembership.id)
                .join(Group, Group.id == GroupMembership.group_id)
                .where(Group.organization_id == organization_id)
                .where(or_(Group.external_provider != PROVIDER_NAME, Group.external_provider.is_(None)))
                .where(GroupMembership.user_id == membership.user_id)
            )
            has_manual_groups = (await db.execute(non_ldap_stmt)).scalar_one_or_none()
            if not has_manual_groups:
                membership.deleted_at = datetime.utcnow()
                logger.info(
                    f"LDAP sync: deactivated org membership for user {membership.user_id} "
                    f"in org {organization_id} (removed from all LDAP groups)"
                )

    async def _get_ldap_groups(self, db: AsyncSession, organization_id: str) -> List[Group]:
        stmt = (
            select(Group)
            .where(Group.organization_id == organization_id)
            .where(Group.external_provider == PROVIDER_NAME)
            .where(Group.deleted_at.is_(None))
        )
        return list((await db.execute(stmt)).scalars().all())
