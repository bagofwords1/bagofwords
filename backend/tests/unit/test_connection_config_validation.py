"""The connection service validates stored config for types that carry a validating config schema."""

import pytest

from app.errors import AppError
from app.services.connection_service import _validate_connection_config

INVALID = {
    "aws_athena": {"region": "eu-west-1", "database": "!acme_db"},
    "postgresql_multi": {"host": "h", "databases": "tenant_*", "table_exclude_pattern": "(unclosed"},
}


@pytest.mark.parametrize("connection_type", list(INVALID))
def test_invalid_config_is_rejected_as_a_bad_request(connection_type):
    with pytest.raises(AppError) as raised:
        _validate_connection_config(connection_type, INVALID[connection_type])
    assert raised.value.status_code == 400
