from pydantic import BaseModel
from typing import Optional
from datetime import datetime
from app.schemas.base import OptionalUTCDatetime
from app.schemas.external_platform_schema import PlatformType

class ExternalUserMappingBase(BaseModel):
    platform_type: PlatformType
    external_user_id: str
    external_email: Optional[str] = None
    external_name: Optional[str] = None
    app_user_id: Optional[str] = None  # Allow null initially
    is_verified: bool = False

class ExternalUserMappingCreate(ExternalUserMappingBase):
    pass

class ExternalUserMappingUpdate(BaseModel):
    external_email: Optional[str] = None
    external_name: Optional[str] = None
    is_verified: Optional[bool] = None

class ExternalUserMappingMinimalSchema(ExternalUserMappingBase):
    last_verified_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class ExternalUserMappingSchema(ExternalUserMappingBase):
    id: str
    organization_id: str
    platform_id: str
    # The verification token is a bearer secret for linking the external
    # identity to an account; it is delivered to that identity only and is
    # never part of an API response.
    verification_expires_at: OptionalUTCDatetime = None
    last_verified_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True