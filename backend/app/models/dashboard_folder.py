"""Folders of dashboards (dashfold01): a tree people organize and share
dashboards with, the way a drive organizes files.

A folder belongs to the person who made it (`owner_id`, who always manages
it). It may sit in another folder (`parent_id`) -- anyone's, as long as they
may edit there. Sharing a folder (`dashboard_folder_shares`) gives a person
or a group a role on it, and on every folder below it that inherits access
(`inherits_access`; off = "limited access": the chain stops there):

- view:   open the folder and the published dashboards in it;
- edit:   that, and edit those dashboards (their editors' rights), add or
          take out dashboards and make folders inside it;
- manage: that, and rename, share, move, delete it.

A dashboard is in at most one folder (`artifacts.folder_id`). Putting it in
a folder never changes who owns it; the folder only adds people who may open
or edit it (services/dashboard_folders.py, dashboard_access). This tree is
its own: it is not the knowledge tree (`folders`, whose items feed agents'
context) and not a project.
"""
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    true,
)

from app.models.base import BaseSchema

ROLES = ("view", "edit", "manage")


class DashboardFolder(BaseSchema):
    __tablename__ = "dashboard_folders"
    organization_id = Column(String(36), ForeignKey("organizations.id", name="fk_dashboard_folders_organization_id"),
                             nullable=False, index=True)
    parent_id = Column(String(36), ForeignKey("dashboard_folders.id", name="fk_dashboard_folders_parent_id"),
                       nullable=True, index=True)
    owner_id = Column(String(36), ForeignKey("users.id", name="fk_dashboard_folders_owner_id"),
                      nullable=False, index=True)
    name = Column(String(160), nullable=False)
    # What the folder is for, shown on its page (/f/{id}). Plain text.
    description = Column(Text, nullable=True)
    # False = limited access: people with a role on the folder above do not
    # get one here.
    inherits_access = Column(Boolean, nullable=False, default=True, server_default=true())
    # General access: 'view' = every member of the organization may view it
    # (and the folders below that inherit); 'none' = only the people listed.
    org_access = Column(String(10), nullable=False, default="none", server_default="none")


# One name per place: among a folder's live children, or among one person's
# root folders (a root has no parent: its owner is the place).
Index(
    "uq_dashboard_folder_sibling",
    DashboardFolder.organization_id,
    func.coalesce(DashboardFolder.parent_id, DashboardFolder.owner_id),
    func.lower(DashboardFolder.name),
    unique=True,
    sqlite_where=DashboardFolder.deleted_at.is_(None),
    postgresql_where=DashboardFolder.deleted_at.is_(None),
)


class DashboardFolderShare(BaseSchema):
    """A role on one folder for one person or one group."""
    __tablename__ = "dashboard_folder_shares"
    __table_args__ = (
        UniqueConstraint("folder_id", "user_id", name="uq_dashboard_folder_share_user"),
        UniqueConstraint("folder_id", "group_id", name="uq_dashboard_folder_share_group"),
        CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_dashboard_folder_shares_one_principal",
        ),
        CheckConstraint("role IN ('view', 'edit', 'manage')", name="ck_dashboard_folder_shares_role"),
    )

    folder_id = Column(String(36), ForeignKey("dashboard_folders.id", name="fk_dashboard_folder_shares_folder_id",
                                              ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id", name="fk_dashboard_folder_shares_user_id", ondelete="CASCADE"),
                     nullable=True, index=True)
    group_id = Column(String(36), ForeignKey("groups.id", name="fk_dashboard_folder_shares_group_id",
                                             ondelete="CASCADE"), nullable=True, index=True)
    role = Column(String(10), nullable=False, default="view", server_default="view")
