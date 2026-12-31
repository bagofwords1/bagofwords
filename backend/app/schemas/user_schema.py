import uuid
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List
from fastapi_users import schemas
from datetime import datetime
from app.schemas.external_user_mapping_schema import ExternalUserMappingMinimalSchema


# class UserBase(BaseModel):
    # email: EmailStr
    # username: str = Field(..., min_length=3, max_length=50)

class UserCreate(schemas.BaseUserCreate):
    # pass
    name: str = Field(..., min_length=3, max_length=50)
    # Optional invite token from the sign-up link. Used only to validate the
    # invite at registration; never persisted on the User row.
    invite_token: Optional[str] = None
    # The first user's "Send me product updates" checkbox. None when the
    # sign-up page did not show it. Never persisted on the User row.
    product_updates: Optional[bool] = None
    #password: str = Field(..., min_length=6)

    def create_update_dict(self):
        d = super().create_update_dict()
        d.pop("invite_token", None)
        d.pop("product_updates", None)
        return d

    def create_update_dict_superuser(self):
        d = super().create_update_dict_superuser()
        d.pop("invite_token", None)
        d.pop("product_updates", None)
        return d

class UserUpdate(schemas.BaseUserUpdate):
    # Allow users to edit their display name from the profile modal. fastapi-users
    # applies this through the standard PATCH /users/me self-update flow.
    name: Optional[str] = Field(None, min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v):
        # Leave it out to keep the name; an account always has one.
        if v is None or not v.strip():
            raise ValueError("name must not be empty")
        return v.strip()

    #password: Optional[str] = Field(None, min_length=6)
    # Optional with `password` on PATCH /users/me; checked when sent (see
    # UserManager.update). Never persisted on the User row.
    current_password: Optional[str] = None

    def create_update_dict(self):
        d = super().create_update_dict()
        d.pop("current_password", None)
        return d

    def create_update_dict_superuser(self):
        d = super().create_update_dict_superuser()
        d.pop("current_password", None)
        return d

class UserRead(schemas.BaseUser[uuid.UUID]):
    name: str
    image_url: Optional[str] = None

    # class Config:
      #  orm_mode = True  # Allows the output model to be compatible with ORM objects

class UserSchema(BaseModel):
    id: str
    name: str
    email: str
    image_url: Optional[str] = None
    external_user_mappings: List[ExternalUserMappingMinimalSchema] = []
    last_login: Optional[datetime] = None
    last_seen: Optional[datetime] = None

    @field_validator("external_user_mappings", mode="before")
    @classmethod
    def _only_current_organization_mappings(cls, value):
        """A person's chat identities are per organization: show only those of
        the organization the request is for (all of them when there is none)."""
        from app.core.request_org import current_request_organization_id

        org_id = current_request_organization_id()
        if org_id is None or not value:
            return value
        return [
            m for m in value
            if getattr(m, "organization_id", None) in (None, org_id)
        ]

    class Config:
        from_attributes = True