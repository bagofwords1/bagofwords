# Enterprise features for BOW
# Licensed under the BOW Enterprise License
# See backend/app/ee/LICENSE for details

from app.ee.license import (
    is_enterprise_licensed,
    get_license_info,
    require_enterprise,
    is_datasource_allowed,
    get_max_users,
    get_max_agents,
    get_max_builder_users,
    get_max_regular_users,
    LicenseInfo,
    enterprise_datasources,
)

__all__ = [
    "is_enterprise_licensed",
    "get_license_info",
    "require_enterprise",
    "is_datasource_allowed",
    "get_max_users",
    "get_max_agents",
    "get_max_builder_users",
    "get_max_regular_users",
    "LicenseInfo",
    "enterprise_datasources",
]
