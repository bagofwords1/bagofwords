"""Functions that used to exist as identical copies in two modules now have
one implementation, and the second module refers to it. Each case fails if
someone re-introduces a private copy, which is how the copies drifted apart
in the first place."""
import importlib

import pytest

# (module that reuses, attribute there, module that owns, attribute there)
CASES = [
    ("app.data_sources.clients._document_text", "sanitize_extracted_text", "app.utils.json_sanitize", "sanitize_utf8"),
    ("app.data_sources.clients.postgresql_multi_client", "_json_leaves", "app.data_sources.clients.postgresql_multi_guard", "_json_leaves"),
    ("app.services.auth_providers", "_generate_pkce_pair", "app.services.connection_oauth_service", "generate_pkce_pair"),
    ("app.ai.tools.implementations.web_fetch", "_content_type_matches", "app.ai.http.safe_client", "_content_type_matches"),
    ("app.ai.tools.implementations.web_fetch", "_parse_html", "app.ai.http.safe_client", "parse_html"),
    ("app.data_sources.clients.google_drive_client", "_ext", "app.data_sources.clients._object_store_common", "_ext"),
    ("app.data_sources.clients.graph_drive_client", "_ext", "app.data_sources.clients._object_store_common", "_ext"),
    ("app.data_sources.clients.network_dir_client", "_ext", "app.data_sources.clients._object_store_common", "_ext"),
    ("app.data_sources.clients.graph_mail_client", "_short", "app.utils.one_line", "one_line"),
    ("app.data_sources.clients.graph_teams_client", "_short", "app.utils.one_line", "one_line"),
    ("app.data_sources.clients.graph_teams_client", "_snippet", "app.utils.one_line", "snippet"),
    ("app.data_sources.clients.slack_messages_client", "_snippet", "app.utils.one_line", "snippet"),
    ("app.services.connection_indexing_service", "_env_seconds", "app.utils.env", "env_seconds"),
    ("app.services.custom_table_jobs", "_env_seconds", "app.utils.env", "env_seconds"),
    ("app.services.indexing_units", "_env_seconds", "app.utils.env", "env_seconds"),
]

# (class that reuses, method, class that owns)
METHODS = [
    ("app.data_sources.clients.opensearch_client:OpenSearchClient", "_flatten_properties", "app.data_sources.clients.elasticsearch_client:ElasticsearchClient"),
    ("app.data_sources.clients.opensearch_client:OpenSearchClient", "_union_table", "app.data_sources.clients.elasticsearch_client:ElasticsearchClient"),
    ("app.data_sources.clients.opensearch_client:OpenSearchClient", "_table_from_mapping", "app.data_sources.clients.elasticsearch_client:ElasticsearchClient"),
    ("app.data_sources.clients.mariadb_client:MariadbClient", "_attach_foreign_keys", "app.data_sources.clients.mysql_client:MysqlClient"),
    ("app.data_sources.clients.mariadb_client:MariadbClient", "get_routines", "app.data_sources.clients.mysql_client:MysqlClient"),
    ("app.ai.llm.clients.azure_client:AzureClient", "_build_content", "app.ai.llm.clients.openai_client:OpenAi"),
    ("app.ai.llm.clients.azure_client:AzureClient", "_translate_messages", "app.ai.llm.clients.openai_client:OpenAi"),
    ("app.ai.llm.clients.azure_client:AzureClient", "_attach_images", "app.ai.llm.clients.openai_client:OpenAi"),
    ("app.ai.llm.clients.openai_responses_client:OpenAIResponsesClient", "generate_image", "app.ai.llm.clients.openai_client:OpenAi"),
]


def _load(spec):
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


@pytest.mark.parametrize("user, user_attr, owner, owner_attr", CASES)
def test_the_second_module_refers_to_the_one_implementation(user, user_attr, owner, owner_attr):
    assert getattr(importlib.import_module(user), user_attr) is getattr(importlib.import_module(owner), owner_attr)


@pytest.mark.parametrize("user, method, owner", METHODS)
def test_the_second_class_refers_to_the_one_method(user, method, owner):
    # getattr on the class gives the plain function for instance and static methods alike.
    assert getattr(_load(user), method) is getattr(_load(owner), method)
