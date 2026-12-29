import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import slack_notification_service as svc


def _make_step(data_type, n_rows):
    rows = [{"name": f"r{i}", "value": i} for i in range(n_rows)]
    columns = [
        {"field": "name", "headerName": "Name"},
        {"field": "value", "headerName": "Value"},
    ]
    return SimpleNamespace(
        id="step-1",
        title="My Table",
        data_model={"type": data_type},
        data={"rows": rows, "columns": columns},
    )


def test_step_row_count():
    assert svc._step_row_count(_make_step("table", 0)) == 0
    assert svc._step_row_count(_make_step("table", 5)) == 5
    assert svc._step_row_count(SimpleNamespace(data=None)) == 0


def _patch_session_returning(step, platform, widget_report_id=None):
    """Return a context-manager session whose execute() yields step then platform.

    db.scalar() answers row_owner's "which conversation owns this widget".
    """
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=widget_report_id)

    step_result = MagicMock()
    step_result.scalar_one_or_none.return_value = step
    platform_result = MagicMock()
    platform_result.scalar_one_or_none.return_value = platform

    db.execute = AsyncMock(side_effect=[step_result, platform_result])

    session_ctx = AsyncMock()
    session_ctx.__aenter__ = AsyncMock(return_value=db)
    session_ctx.__aexit__ = AsyncMock(return_value=False)

    session_maker = MagicMock(return_value=session_ctx)
    return session_maker


@pytest.mark.asyncio
@pytest.mark.parametrize("n_rows", [0, 1, 9])
async def test_small_table_is_not_sent(n_rows):
    step = _make_step("table", n_rows)
    platform = SimpleNamespace(platform_type="slack", organization_id="org-1")
    adapter = AsyncMock()

    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform)),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1",
            external_user_id="U1",
            organization_id="org-1",
            platform_type="slack",
        )

    adapter.send_dm_in_thread.assert_not_called()
    adapter.send_file_in_thread.assert_not_called()


@pytest.mark.asyncio
async def test_large_table_is_sent():
    step = _make_step("table", 10)
    platform = SimpleNamespace(platform_type="slack", organization_id="org-1")
    adapter = AsyncMock()
    adapter.send_file_in_thread = AsyncMock(return_value=True)

    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform)),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1",
            external_user_id="U1",
            organization_id="org-1",
            platform_type="slack",
        )

    # 10 rows >= threshold → CSV is uploaded
    adapter.send_file_in_thread.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("n_rows", [5, 10, 50])
async def test_teams_table_is_never_sent(n_rows):
    # Teams gets the data via the agent's text answer (which renders its own
    # markdown table), so the pipeline must not send a duplicate raw table —
    # regardless of row count.
    step = _make_step("table", n_rows)
    platform = SimpleNamespace(platform_type="teams", organization_id="org-1")
    adapter = AsyncMock()

    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform)),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1",
            external_user_id="U1",
            organization_id="org-1",
            platform_type="teams",
        )

    adapter.send_dm_in_thread.assert_not_called()
    adapter.send_file_in_thread.assert_not_called()


@pytest.mark.asyncio
async def test_small_count_is_still_sent():
    # Counts are scalar answers, not tabular data — the threshold must not apply.
    step = _make_step("count", 1)
    platform = SimpleNamespace(platform_type="slack", organization_id="org-1")
    adapter = AsyncMock()
    adapter.send_dm_in_thread = AsyncMock(return_value=True)

    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform)),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1",
            external_user_id="U1",
            organization_id="org-1",
            platform_type="slack",
        )

    adapter.send_dm_in_thread.assert_called_once()


def _make_whatsapp_step(n_rows):
    """A conversation's table step (it has a widget), as WhatsApp table linking needs."""
    step = _make_step("table", n_rows)
    step.widget_id = "widget-1"
    step.query_id = "query-1"
    return step


@pytest.mark.asyncio
async def test_whatsapp_large_table_sends_report_link_not_csv():
    # WhatsApp: a raw CSV is useless on a phone, so a large table goes out as a
    # link to the full report in BOW instead of a file upload.
    step = _make_whatsapp_step(10)
    platform = SimpleNamespace(platform_type="whatsapp", organization_id="org-1")
    adapter = AsyncMock()
    adapter.send_dm_in_thread = AsyncMock(return_value=True)
    adapter.send_file_in_thread = AsyncMock(return_value=True)

    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform, widget_report_id="rep-abc")),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1",
            external_user_id="U1",
            organization_id="org-1",
            platform_type="whatsapp",
        )

    adapter.send_file_in_thread.assert_not_called()          # no CSV upload
    adapter.send_dm_in_thread.assert_called_once()
    sent_text = adapter.send_dm_in_thread.call_args.args[1]
    assert "/sessions/rep-abc" in sent_text                   # links to THIS report


@pytest.mark.asyncio
@pytest.mark.parametrize("n_rows", [0, 1, 9])
async def test_whatsapp_small_table_is_not_sent(n_rows):
    # Small results are described in the agent's prose answer — no link, no file.
    step = _make_whatsapp_step(n_rows)
    platform = SimpleNamespace(platform_type="whatsapp", organization_id="org-1")
    adapter = AsyncMock()

    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform, widget_report_id="rep-123")),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1",
            external_user_id="U1",
            organization_id="org-1",
            platform_type="whatsapp",
        )

    adapter.send_dm_in_thread.assert_not_called()
    adapter.send_file_in_thread.assert_not_called()


def _make_chart_step():
    step = _make_step("bar_chart", 3)
    step.widget_id, step.query_id, step.view = "widget-1", "query-1", None
    return step


async def _send_chart(image_path, platform_type="whatsapp", user="U-chart"):
    platform = SimpleNamespace(platform_type=platform_type, organization_id="org-1")
    adapter = AsyncMock()
    adapter.send_dm_in_thread = AsyncMock(return_value=True)
    adapter.send_file_in_thread = AsyncMock(return_value=True)
    with (
        patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(_make_chart_step(), platform, widget_report_id="rep-chart")),
        patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
        patch.object(svc, "render_chart_image", AsyncMock(return_value=image_path)),
        patch.object(svc, "_org_locale", AsyncMock(return_value="en")),
    ):
        await svc.send_step_result_to_slack(
            step_id="step-1", external_user_id=user, organization_id="org-1", platform_type=platform_type,
        )
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize("platform_type", ["whatsapp", "slack"])
async def test_chart_is_sent_as_an_image_and_cleaned_up(tmp_path, platform_type):
    image = tmp_path / "chart.png"
    image.write_bytes(b"png")
    adapter = await _send_chart(str(image), platform_type)
    adapter.send_file_in_thread.assert_called_once()
    adapter.send_dm_in_thread.assert_not_called()
    assert not image.exists()


@pytest.mark.asyncio
async def test_chart_without_an_image_is_sent_as_a_report_link():
    # A radar chart, or a browser that failed: never silence.
    adapter = await _send_chart(None, user="U-chart-link")
    adapter.send_file_in_thread.assert_not_called()
    assert "/sessions/rep-chart" in adapter.send_dm_in_thread.call_args.args[1]


@pytest.mark.asyncio
async def test_whatsapp_report_link_sent_once_per_report():
    # Several table steps of one answer share a report: the user gets its
    # link once, not once per table.
    platform = SimpleNamespace(platform_type="whatsapp", organization_id="org-1")
    adapter = AsyncMock()
    adapter.send_dm_in_thread = AsyncMock(return_value=True)

    for _ in range(3):
        step = _make_whatsapp_step(10)
        with (
            patch.object(svc, "create_async_session_factory", return_value=_patch_session_returning(step, platform, widget_report_id="rep-dup")),
            patch.object(svc.PlatformAdapterFactory, "create_adapter", return_value=adapter),
        ):
            await svc.send_step_result_to_slack(
                step_id="step-1",
                external_user_id="U-dedup",
                organization_id="org-1",
                platform_type="whatsapp",
            )

    adapter.send_dm_in_thread.assert_called_once()

