import secrets
import hashlib
from typing import List, Optional
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from fastapi import HTTPException

from app.models.api_key import ApiKey
from app.models.user import User
from app.models.organization import Organization
from app.schemas.api_key_schema import ApiKeyCreate, ApiKeyResponse, ApiKeyCreated
from app.services.api_keys_policy import user_api_keys_allowed


class ApiKeyService:
    
    def _generate_api_key(self) -> tuple[str, str, str]:
        """Generate a new API key.
        
        Returns:
            tuple: (full_key, key_hash, key_prefix)
        """
        # Generate 32 random bytes and encode as base64-like string
        random_bytes = secrets.token_urlsafe(32)
        full_key = f"bow_{random_bytes}"
        
        # Hash the key for storage
        key_hash = hashlib.sha256(full_key.encode()).hexdigest()
        
        # Store prefix for identification (e.g., "bow_abc123...")
        key_prefix = full_key[:12]
        
        return full_key, key_hash, key_prefix

    def _hash_api_key(self, key: str) -> str:
        """Hash an API key for comparison."""
        return hashlib.sha256(key.encode()).hexdigest()

    async def create_api_key(
        self,
        db: AsyncSession,
        data: ApiKeyCreate,
        user: User,
        organization: Organization,
        service_account_id: Optional[str] = None,
    ) -> ApiKeyCreated:
        """Create a new API key for a user within an organization.

        The full key is only returned once upon creation. Store it securely.

        When ``service_account_id`` is set, the key belongs to a service
        account: ``user`` is its backing users row.
        """
        full_key, key_hash, key_prefix = self._generate_api_key()

        api_key = ApiKey(
            user_id=user.id,
            organization_id=organization.id,
            service_account_id=service_account_id,
            name=data.name,
            key_hash=key_hash,
            key_prefix=key_prefix,
            expires_at=data.expires_at,
        )
        
        db.add(api_key)
        await db.commit()
        await db.refresh(api_key)
        
        return ApiKeyCreated(
            id=api_key.id,
            name=api_key.name,
            key_prefix=api_key.key_prefix,
            created_at=api_key.created_at,
            expires_at=api_key.expires_at,
            last_used_at=api_key.last_used_at,
            key=full_key,
        )

    async def list_api_keys(
        self,
        db: AsyncSession,
        user: User,
        exclude_organization_ids: Optional[List[str]] = None,
    ) -> List[ApiKeyResponse]:
        """List all API keys for a user, except those of ``exclude_organization_ids``."""
        query = select(ApiKey).where(ApiKey.user_id == user.id).where(ApiKey.deleted_at.is_(None))
        if exclude_organization_ids:
            query = query.where(ApiKey.organization_id.not_in(exclude_organization_ids))
        result = await db.execute(query.order_by(ApiKey.created_at.desc()))
        api_keys = result.scalars().all()
        return [ApiKeyResponse.model_validate(key) for key in api_keys]

    async def delete_api_key(
        self,
        db: AsyncSession,
        key_id: str,
        user: User,
        exclude_organization_ids: Optional[List[str]] = None,
    ) -> bool:
        """Revoke an API key (soft delete); not one of ``exclude_organization_ids``.
        
        Returns True if deleted, raises HTTPException if not found.
        """
        query = (
            select(ApiKey)
            .where(ApiKey.id == key_id)
            .where(ApiKey.user_id == user.id)
            .where(ApiKey.deleted_at.is_(None))
        )
        if exclude_organization_ids:
            query = query.where(ApiKey.organization_id.not_in(exclude_organization_ids))
        result = await db.execute(query)
        api_key = result.scalar_one_or_none()
        
        if not api_key:
            raise HTTPException(status_code=404, detail="API key not found")
        
        # Soft delete
        api_key.deleted_at = datetime.utcnow()
        await db.commit()
        
        return True

    async def get_user_by_api_key(
        self,
        db: AsyncSession,
        api_key: str,
    ) -> Optional[User]:
        """Validate an API key and return the associated user.
        
        Returns None if the key is invalid, expired, or deleted.
        """
        user, _key = await self.get_user_and_key_by_api_key(db, api_key)
        return user

    async def get_user_and_key_by_api_key(
        self,
        db: AsyncSession,
        api_key: str,
    ) -> tuple[Optional[User], Optional[ApiKey]]:
        """Validate an API key and return ``(user, key row)``.

        ``(None, None)`` if the key is invalid, expired, or deleted. The key
        row tells the caller which organization the key was created in.
        """
        resolved = await self._resolve_api_key(db, api_key)
        return resolved if resolved is not None else (None, None)

    async def _resolve_api_key(self, db: AsyncSession, api_key: str):
        if not api_key or not api_key.startswith("bow_"):
            return None
        
        # Hash the provided key
        key_hash = self._hash_api_key(api_key)
        
        # Look up the API key
        result = await db.execute(
            select(ApiKey)
            .where(ApiKey.key_hash == key_hash)
            .where(ApiKey.deleted_at.is_(None))
        )
        api_key_obj = result.scalar_one_or_none()
        
        if not api_key_obj:
            return None
        
        # Check expiration
        if api_key_obj.expires_at and api_key_obj.expires_at < datetime.utcnow():
            return None

        # Service-account keys: reject if the account is disabled or deleted so
        # disabling an account instantly kills all of its keys.
        if api_key_obj.service_account_id:
            from app.models.service_account import ServiceAccount
            sa_result = await db.execute(
                select(ServiceAccount).where(
                    ServiceAccount.id == api_key_obj.service_account_id,
                    ServiceAccount.disabled_at.is_(None),
                    ServiceAccount.deleted_at.is_(None),
                )
            )
            if sa_result.scalar_one_or_none() is None:
                return None

        # Get the user
        user_result = await db.execute(
            select(User).where(User.id == api_key_obj.user_id)
        )
        user = user_result.scalar_one_or_none()
        if user is None:
            return None

        # Personal keys follow the account: a deactivated user (removed from
        # their last organization, or SCIM-deprovisioned) must not keep a
        # working credential. The JWT and OAuth-token paths already re-assert
        # is_active per request; this is the third one. Service-account keys are
        # exempt — their backing user row is is_active=False by construction and
        # their kill switch is ServiceAccount.disabled_at, checked above.
        if not api_key_obj.service_account_id and not user.is_active:
            return None

        # Personal keys also follow the org setting `allow_user_api_keys`:
        # turned off, they stop authenticating (and work again once it is
        # turned back on, since nothing is revoked). Service-account keys are
        # governed by their own disable switch above.
        if not api_key_obj.service_account_id and not await user_api_keys_allowed(
            db, api_key_obj.organization_id
        ):
            return None

        # Update last_used_at
        api_key_obj.last_used_at = datetime.utcnow()
        await db.commit()

        return user, api_key_obj

    async def get_organization_by_api_key(
        self,
        db: AsyncSession,
        api_key: str,
    ) -> Optional[Organization]:
        """Get the organization associated with an API key.
        
        Returns None if the key is invalid, expired, or deleted.
        """
        if not api_key or not api_key.startswith("bow_"):
            return None
        
        # Hash the provided key
        key_hash = self._hash_api_key(api_key)
        
        # Look up the API key
        result = await db.execute(
            select(ApiKey)
            .where(ApiKey.key_hash == key_hash)
            .where(ApiKey.deleted_at.is_(None))
        )
        api_key_obj = result.scalar_one_or_none()
        
        if not api_key_obj:
            return None
        
        # Check expiration
        if api_key_obj.expires_at and api_key_obj.expires_at < datetime.utcnow():
            return None

        # A personal key the org has turned off resolves to no org either, so
        # no caller can use it to pick an organization (see _resolve_api_key).
        if not api_key_obj.service_account_id and not await user_api_keys_allowed(
            db, api_key_obj.organization_id
        ):
            return None

        # Get the organization
        org_result = await db.execute(
            select(Organization).where(Organization.id == api_key_obj.organization_id)
        )
        return org_result.scalar_one_or_none()


