from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, func
from fastapi import HTTPException
from typing import List, Optional
from datetime import datetime, timedelta
import secrets

from app.models.external_user_mapping import ExternalUserMapping
from app.models.user import User
from app.models.organization import Organization
from app.schemas.external_user_mapping_schema import (
    ExternalUserMappingCreate,
    ExternalUserMappingUpdate,
    ExternalUserMappingSchema
)

# How long an unused verification link works. Short on purpose: the link is
# delivered into the chat, and whoever opens it while signed in binds that chat
# identity to their account. A person who misses it writes again and gets a
# fresh one (every message from an unverified sender issues a new link).
VERIFICATION_LINK_LIFETIME = timedelta(hours=1)


def _linked_user_may_receive(mapping: Optional[ExternalUserMapping]) -> bool:
    """A link stands for its person only while their account is active.
    SCIM deprovisions by clearing ``is_active`` and keeps the membership row."""
    user = getattr(mapping, "user", None)
    if user is None:
        return True
    return bool(getattr(user, "is_service_account", False) or getattr(user, "is_active", False))


class ExternalUserMappingService:
    
    async def create_mapping(
        self, 
        db: AsyncSession, 
        organization: Organization,
        mapping_data: ExternalUserMappingCreate,
        platform_id: str = None
    ) -> ExternalUserMappingSchema:
        """Create a new external user mapping"""
        
        # Check if mapping already exists
        existing_mapping = await self.get_mapping_by_external_id(
            db, organization.id, mapping_data.platform_type, mapping_data.external_user_id
        )
        if existing_mapping:
            raise HTTPException(
                status_code=400, 
                detail="External user mapping already exists"
            )
        
        # Only verify app user if app_user_id is provided
        if mapping_data.app_user_id:
            await self._verify_app_user(db, mapping_data.app_user_id, organization.id)
        
        # Create mapping
        mapping = ExternalUserMapping(
            organization_id=organization.id,
            platform_id=platform_id,  # Use the provided platform_id
            platform_type=mapping_data.platform_type,
            external_user_id=mapping_data.external_user_id,
            external_email=mapping_data.external_email,
            external_name=mapping_data.external_name,
            app_user_id=mapping_data.app_user_id,
            is_verified=mapping_data.is_verified
        )
        
        db.add(mapping)
        await db.commit()
        await db.refresh(mapping)
        
        return ExternalUserMappingSchema.from_orm(mapping)
    
    async def get_mappings(
        self, 
        db: AsyncSession, 
        organization: Organization,
        platform_type: Optional[str] = None
    ) -> List[ExternalUserMappingSchema]:
        """Get all external user mappings for an organization"""
        
        stmt = select(ExternalUserMapping).where(
            ExternalUserMapping.organization_id == organization.id
        )
        
        if platform_type:
            stmt = stmt.where(ExternalUserMapping.platform_type == platform_type)
        
        result = await db.execute(stmt)
        mappings = result.scalars().all()
        
        return [ExternalUserMappingSchema.from_orm(mapping) for mapping in mappings]
    
    async def get_mapping_by_external_id(
        self, 
        db: AsyncSession, 
        organization_id: str,
        platform_type: str,
        external_user_id: str
    ) -> Optional[ExternalUserMapping]:
        """Get mapping by external user ID"""
        
        stmt = select(ExternalUserMapping).where(
            and_(
                ExternalUserMapping.organization_id == organization_id,
                ExternalUserMapping.platform_type == platform_type,
                ExternalUserMapping.external_user_id == external_user_id
            )
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()
    
    async def get_mapping_by_app_user(
        self, 
        db: AsyncSession, 
        organization_id: str,
        platform_type: str,
        app_user_id: str
    ) -> Optional[ExternalUserMapping]:
        """The user's mapping on this platform type.

        A user can hold several: the unique key is the external id, so linking
        from a second phone (or a relink from a new number) adds a row.
        ``scalar_one_or_none`` raised MultipleResultsFound for them, which
        failed a broadcast's "Send me a test" with a bare 500. Prefer a
        verified mapping, then the one they last wrote from, then the newest.
        """
        stmt = (
            select(ExternalUserMapping)
            .where(
                and_(
                    ExternalUserMapping.organization_id == organization_id,
                    ExternalUserMapping.platform_type == platform_type,
                    ExternalUserMapping.app_user_id == app_user_id
                )
            )
            .order_by(
                ExternalUserMapping.is_verified.desc(),
                ExternalUserMapping.last_inbound_at.is_(None),
                ExternalUserMapping.last_inbound_at.desc(),
                ExternalUserMapping.last_verified_at.is_(None),
                ExternalUserMapping.last_verified_at.desc(),
                ExternalUserMapping.created_at.desc(),
            )
            .limit(1)
        )
        result = await db.execute(stmt)
        mapping = result.scalars().first()
        # Outbound sends (broadcasts, notifications, forwarded prompts) find
        # their recipient here: a deactivated account has none.
        return mapping if _linked_user_may_receive(mapping) else None

    async def unverify_user_mappings(
        self,
        db: AsyncSession,
        app_user_id: str,
        organization_id: Optional[str] = None,
    ) -> None:
        """Drop the standing trust of a person's chat links (in one
        organization, or everywhere). Their next message re-enters the verify
        flow. Does not commit: the caller owns the transaction."""
        from sqlalchemy import update

        stmt = update(ExternalUserMapping).where(ExternalUserMapping.app_user_id == str(app_user_id))
        if organization_id is not None:
            stmt = stmt.where(ExternalUserMapping.organization_id == str(organization_id))
        await db.execute(stmt.values(is_verified=False).execution_options(synchronize_session=False))

    async def update_mapping(
        self, 
        db: AsyncSession, 
        mapping_id: str,
        mapping_data: ExternalUserMappingUpdate,
        organization: Organization
    ) -> ExternalUserMappingSchema:
        """Update an external user mapping"""
        
        mapping = await self._get_mapping_by_id(db, mapping_id, organization.id)
        
        # Update fields
        if mapping_data.external_email is not None:
            mapping.external_email = mapping_data.external_email
        if mapping_data.external_name is not None:
            mapping.external_name = mapping_data.external_name
        if mapping_data.is_verified is not None:
            mapping.is_verified = mapping_data.is_verified
            if mapping_data.is_verified:
                mapping.last_verified_at = datetime.utcnow()
        
        await db.commit()
        await db.refresh(mapping)
        
        return ExternalUserMappingSchema.from_orm(mapping)
    
    async def delete_mapping(
        self, 
        db: AsyncSession, 
        mapping_id: str,
        organization: Organization
    ) -> bool:
        """Delete an external user mapping"""
        
        mapping = await self._get_mapping_by_id(db, mapping_id, organization.id)
        
        await db.delete(mapping)
        await db.commit()
        
        return True
    
    async def generate_verification_token(
        self, 
        db: AsyncSession, 
        mapping_id: str,
        organization: Organization
    ) -> str:
        """Generate a verification token for a mapping"""
        
        mapping = await self._get_mapping_by_id(db, mapping_id, organization.id)
        
        # Generate secure token
        token = secrets.token_urlsafe(32)
        mapping.verification_token = token
        mapping.verification_expires_at = datetime.utcnow() + VERIFICATION_LINK_LIFETIME
        
        await db.commit()
        
        return token
    
    async def verify_token(
        self, 
        db: AsyncSession, 
        token: str
    ) -> dict:
        """Verify a verification token"""
        
        stmt = select(ExternalUserMapping).where(
            and_(
                ExternalUserMapping.verification_token == token,
                ExternalUserMapping.verification_expires_at > datetime.utcnow()
            )
        )
        result = await db.execute(stmt)
        mapping = result.scalar_one_or_none()
        
        if not mapping:
            return {"success": False, "error": "Invalid or expired verification token"}
        
        # Mark as verified
        mapping.is_verified = True
        mapping.verification_token = None
        mapping.verification_expires_at = None
        mapping.last_verified_at = datetime.utcnow()
        
        await db.commit()
        
        return {
            "success": True,
            "mapping_id": mapping.id,
            "external_email": mapping.external_email,
            "platform_type": mapping.platform_type
        }
    
    async def find_user_by_email(
        self, 
        db: AsyncSession, 
        organization_id: str,
        email: str
    ) -> Optional[User]:
        """Find app user by email in organization"""
        
        from app.models.membership import Membership
        
        if not email:
            return None

        # Case-insensitive match - external platforms may return mixed case
        normalized = email.strip().lower()
        stmt = select(User).join(Membership).where(
            and_(
                func.lower(User.email) == normalized,
                Membership.organization_id == organization_id,
                Membership.deleted_at.is_(None),
            )
        )
        result = await db.execute(stmt)
        users = result.scalars().all()
        if len(users) != 1:
            return None
        return users[0]
    
    async def _get_mapping_by_id(
        self, 
        db: AsyncSession, 
        mapping_id: str,
        organization_id: str
    ) -> ExternalUserMapping:
        """Get mapping by ID with organization check"""
        
        stmt = select(ExternalUserMapping).where(
            and_(
                ExternalUserMapping.id == mapping_id,
                ExternalUserMapping.organization_id == organization_id
            )
        )
        result = await db.execute(stmt)
        mapping = result.scalar_one_or_none()
        
        if not mapping:
            raise HTTPException(status_code=404, detail="External user mapping not found")
        
        return mapping
    
    async def _verify_app_user(
        self, 
        db: AsyncSession, 
        app_user_id: str,
        organization_id: str
    ) -> User:
        """Verify app user exists and belongs to organization"""
        
        from app.models.membership import Membership
        
        # Join users with memberships to find users in the organization
        stmt = select(User).join(Membership).where(
            and_(
                User.id == app_user_id,
                Membership.organization_id == organization_id,
                Membership.deleted_at.is_(None),
            )
        )
        result = await db.execute(stmt)
        user = result.scalars().first()
        
        if not user:
            raise HTTPException(
                status_code=404, 
                detail="App user not found or not a member of this organization"
            )
        
        return user

    async def get_mapping_by_token(self, db: AsyncSession, token: str) -> Optional[ExternalUserMapping]:
        """Get mapping by verification token"""
        stmt = select(ExternalUserMapping).where(
            and_(
                ExternalUserMapping.verification_token == token,
                ExternalUserMapping.verification_expires_at > datetime.utcnow()
            )
        )
        result = await db.execute(stmt)
        mapping = result.scalar_one_or_none() 
        return mapping

    async def complete_verification(
        self, 
        db: AsyncSession, 
        token: str,
        current_user: User
    ) -> dict:
        """Complete verification by linking to signed-in user"""
        mapping = await self.get_mapping_by_token(db, token)

        if not mapping:
            # Try to find a mapping for this user that is already verified
            # (Optional: you could also look up by current_user.id and platform_type)
            stmt = select(ExternalUserMapping).where(
                and_(
                    ExternalUserMapping.app_user_id == current_user.id,
                    ExternalUserMapping.is_verified == True,
                    ExternalUserMapping.verification_token == None
                )
            )
            result = await db.execute(stmt)
            already_verified = result.scalar_one_or_none()
            if already_verified:
                return {
                    "success": True,
                    "already_verified": True,
                    "message": "Your account is already verified.",
                    "mapping_id": already_verified.id,
                    "external_user_id": already_verified.external_user_id,
                    "platform_type": already_verified.platform_type
                }
            return {"success": False, "error": "Invalid or expired verification token"}
        
        # If mapping is already verified, return a friendly message
        if mapping.is_verified:
            return {
                "success": True,
                "already_verified": True,
                "message": "Your account is already verified.",
                "mapping_id": mapping.id,
                "external_user_id": mapping.external_user_id,
                "platform_type": mapping.platform_type
            }
        
        # A chat identity can only be linked to a member of the organization
        # the link was issued for.
        from app.core.permission_resolver import principal_belongs_to_org
        if not await principal_belongs_to_org(db, current_user, mapping.organization_id):
            return {
                "success": False,
                "error": "Your account is not a member of the organization this link belongs to",
                "platform_type": mapping.platform_type,
            }

        # Update mapping with user info
        mapping.app_user_id = current_user.id
        mapping.external_email = current_user.email
        mapping.external_name = current_user.name
        mapping.is_verified = True
        mapping.verification_token = None
        mapping.verification_expires_at = None
        mapping.last_verified_at = datetime.utcnow()
        
        await db.commit()

        if mapping.platform_type in ("slack", "teams"):
            from app.models.external_platform import ExternalPlatform
            from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory

            platform = await db.get(ExternalPlatform, mapping.platform_id)
            if not platform:
                return {"success": False, "error": "Platform not found", "platform_type": mapping.platform_type}

            adapter = PlatformAdapterFactory.create_adapter(platform)
            platform_name = mapping.platform_type.capitalize()
            await adapter.send_dm(
                mapping.external_user_id,
                f"Your account has been verified! You can now use the {platform_name} integration.",
            )

        try:
            from app.ee.audit.service import audit_service
            await audit_service.log(
                db=db, organization_id=str(mapping.organization_id),
                action="external_user_mapping.verified",
                user_id=str(current_user.id), resource_type="external_user_mapping",
                resource_id=str(mapping.id),
                details={"platform_type": mapping.platform_type,
                         "external_user_id": mapping.external_user_id},
            )
        except Exception:
            pass

        return {
            "success": True,
            "mapping_id": mapping.id,
            "external_user_id": mapping.external_user_id,
            "platform_type": mapping.platform_type
        }

    async def get_user_by_id(self, db: AsyncSession, user_id: str) -> Optional[User]:
        """Get user by ID"""
        stmt = select(User).where(User.id == user_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()