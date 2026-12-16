import pytest

from app.models.artifact import Artifact
from app.schemas.dashboard_schema import DashboardSettingsSchema
from app.services.dashboard_settings_service import get_settings


@pytest.mark.parametrize(("stored", "expected"), [(None, 7), (30, 30)])
def test_settings_return_the_default_until_a_dashboard_has_a_saved_lookback(stored, expected):
    artifact = Artifact(shared_run_identity="viewer", prerun_visited_within_days=stored)

    assert DashboardSettingsSchema.model_validate(get_settings(artifact)).prerun_visited_within_days == expected
