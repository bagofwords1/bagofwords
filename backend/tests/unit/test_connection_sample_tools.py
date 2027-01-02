"""The add-connection catalog says which tools a connector is known to offer.

Only tools the code itself defines are named before a connection exists: a
connector's built-in actions and a remote server's fixed operations. Tools
that live on someone else's server are unknown until then.
"""
from app.data_sources.clients.connector_actions import NATIVE_ACTION_TYPES, actions_for_type
from app.schemas.data_source_registry import REGISTRY, list_available_data_sources


def _served() -> dict:
    return {row["type"]: row for row in list_available_data_sources()}


def test_connectors_with_built_in_actions_name_exactly_those_actions():
    served = _served()
    checked = 0
    for type_ in NATIVE_ACTION_TYPES:
        if type_ not in served:
            continue  # hidden in this environment (licence, missing driver)
        expected = [action.name for action in actions_for_type(type_)]
        assert expected, f"{type_} is listed as having actions but declares none"
        assert served[type_]["sample_tools"] == expected
        checked += 1
    assert checked, "no connector with built-in actions is served at all"


def test_tools_that_live_on_another_server_are_not_guessed():
    served = _served()
    for type_ in ("mcp", "custom_api"):
        assert served[type_]["sample_tools"] is None


def test_a_connector_without_tools_carries_none():
    served = _served()
    tool_less = [
        type_ for type_, entry in REGISTRY.items()
        if type_ in served
        and type_ not in NATIVE_ACTION_TYPES
        and "allowed_operations" not in entry.config_schema.model_fields
    ]
    assert "postgresql" in tool_less
    assert all(served[type_]["sample_tools"] is None for type_ in tool_less)


def test_every_served_tool_list_is_names_without_repeats():
    for row in list_available_data_sources():
        tools = row["sample_tools"]
        if tools is None:
            continue
        assert tools and all(isinstance(name, str) and name for name in tools), row["type"]
        assert len(set(tools)) == len(tools), row["type"]


def test_a_sign_in_method_that_changes_where_the_catalog_lives_is_listed():
    """A drive's catalog is each member's own, except on a service account.
    The dialog reads this to know whether a save starts a shared discovery."""
    served = _served()
    for type_, entry in REGISTRY.items():
        if type_ not in served:
            continue
        overrides = {
            name: variant.catalog_ownership
            for name, variant in (entry.credentials_auth.by_auth or {}).items()
            if variant.catalog_ownership
        }
        assert served[type_]["catalog_ownership_by_auth"] == overrides
        assert served[type_]["default_auth"] == entry.credentials_auth.default
    if "google_drive" in served:
        assert served["google_drive"]["catalog_ownership"] == "per_user"
        assert served["google_drive"]["catalog_ownership_by_auth"].get("service_account") == "shared"
