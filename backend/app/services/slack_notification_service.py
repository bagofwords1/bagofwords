import os
import time
import uuid
import csv
import logging
from sqlalchemy import select
from sqlalchemy.orm import lazyload, selectinload

from app.ai.prompt_language import resolve_locale
from app.models.step import Step
from app.models.widget import Widget
from app.models.completion import Completion
from app.models.organization_settings import OrganizationSettings
from app.models.visualization import Visualization
from app.settings.database import create_async_session_factory
from app.services.chart_image_service import render_chart_image
from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory
from app.services.row_owner import step_report_id

# This service runs as a fire-and-forget asyncio.create_task() spawned
# from Step.after_update. The bg task outlives the request that created
# it, so any print() here would raise ValueError("I/O operation on
# closed file") whenever uvicorn rotated stdout under us. Use the
# standard module logger.
logger = logging.getLogger(__name__)

# Below this row count, we don't send table data to Slack/WhatsApp (a CSV on
# Slack, a report link on WhatsApp).
# The agent's text answer already describes small results in prose (the
# planner is instructed to do so for small datasets), so attaching a CSV
# on top is noise. Larger results still go through so the user can
# scan/download them (Slack) or open the full table in BOW (WhatsApp). Teams skips table sends entirely (see
# send_step_result_to_slack): the agent's text answer renders its own
# markdown table there, so a second raw table is a duplicate.
MIN_ROWS_TO_SEND = 10


def _step_row_count(step: 'Step') -> int:
    """Return the number of data rows on a step, or 0 if unavailable."""
    try:
        rows = (step.data or {}).get('rows')
        return len(rows) if rows else 0
    except Exception:
        return 0


def df_to_csv(data: dict) -> str:
    """Creates a CSV file from dictionary data."""
    rows = data.get('rows', [])
    columns = data.get('columns', [])

    if not rows or not columns:
        return None

    headers = [col.get('headerName', col.get('field', '')) for col in columns]
    fields = [col['field'] for col in columns]

    try:
        csv_path = f"/tmp/{uuid.uuid4()}.csv"
        with open(csv_path, 'w', newline='') as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(headers)
            for row in rows:
                writer.writerow([row.get(field, '') for field in fields])
        return csv_path
    except Exception as e:
        logger.warning("Error creating CSV file: %s", e)
        return None

async def _handle_table_step_dm(adapter, external_user_id: str, step: 'Step', thread_ts: str = None, channel_id: str = None):
    """Handles sending table data as a CSV file, optionally in a thread."""
    title = step.title or "Table Data"

    file_path = df_to_csv(step.data)
    if not file_path:
        return False

    success = False
    try:
        success = await adapter.send_file_in_thread(external_user_id, file_path, title, thread_ts, channel_id=channel_id)
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)
    return success

# (external_user_id, report_id) -> monotonic time the WhatsApp report link was
# sent. Per-process only; it just keeps one answer from repeating its link.
_REPORT_LINK_DEDUP_SECONDS = 120
_recent_report_links: dict = {}


async def _handle_step_link(adapter, db, external_user_id: str, step: 'Step', thread_ts: str = None, channel_id: str = None):
    """Link to the result in BOW: a full table on WhatsApp instead of a raw CSV
    file, or a chart that has no still image.

    A UUID-named CSV attachment is useless inside a phone chat — the customer
    can't open or act on it. A link opens the real, interactive table in the
    web report instead.
    """
    from app.settings.config import settings
    # row_owner, not step.widget.report: a published dashboard's copy has no
    # widget, and this is the one place that resolves a step's conversation.
    report_id = await step_report_id(db, step)
    if not report_id:
        logger.info("SLACK_NOTIFIER: No conversation for step %s; skipping report link", step.id)
        return False
    # Every step of one answer belongs to the same report, so they would
    # all send the same URL. Send it once per user+report within a short window.
    key = (external_user_id, report_id)
    now = time.monotonic()
    for k, ts in list(_recent_report_links.items()):
        if now - ts > _REPORT_LINK_DEDUP_SECONDS:
            del _recent_report_links[k]
    if key in _recent_report_links:
        logger.info("SLACK_NOTIFIER: Report link for %s already sent; skipping duplicate", report_id)
        return True
    _recent_report_links[key] = now
    title = step.title or "Result"
    url = f"{settings.bow_config.base_url}/reports/{report_id}"
    # Bare URL (not a markdown link): both apps auto-link it; *title* is bold in both.
    msg = f"*{title}*\n{url}"
    return await adapter.send_dm_in_thread(external_user_id, msg, thread_ts, channel_id=channel_id)

async def _chart_view(db, step: 'Step') -> dict | None:
    """The chart as the report shows it (type, units, colours): it lives on the
    query's visualization; the step only has the data model."""
    view = await db.scalar(
        select(Visualization.view)
        .where(Visualization.query_id == str(step.query_id), Visualization.artifact_release_id.is_(None))
        .order_by(Visualization.created_at.desc())
        .limit(1)
    ) if step.query_id else None
    return view or step.view


async def _org_locale(db, organization_id: str) -> str:
    org_settings = await db.scalar(
        select(OrganizationSettings).options(lazyload("*")).where(OrganizationSettings.organization_id == str(organization_id))
    )
    return resolve_locale(org_settings)


async def _handle_chart_step_dm(adapter, db, organization_id: str, external_user_id: str, step: 'Step', thread_ts: str = None, channel_id: str = None, platform_type: str = None):
    """Handles sending chart data (as an image), optionally in a thread."""
    title = step.title or "Chart"

    # Teams: send text summary (Bot Connector doesn't support data: URLs for image uploads)
    # Google Chat: media upload rejects app-auth credentials, so same fallback.
    if platform_type in ("teams", "google_chat"):
        bold = f"**{title}**" if platform_type == "teams" else f"*{title}*"
        msg = f"{bold}\n_Chart visualization is available in the web report._"
        return await adapter.send_dm_in_thread(external_user_id, msg, thread_ts, channel_id=channel_id)

    file_path = await render_chart_image(
        title=title, view=await _chart_view(db, step), data_model=step.data_model, data=step.data,
        locale=await _org_locale(db, organization_id),
    )
    if not file_path:
        # No still image for this type, no rows, or the browser failed.
        return await _handle_step_link(adapter, db, external_user_id, step, thread_ts, channel_id)

    success = False
    try:
        success = await adapter.send_file_in_thread(external_user_id, file_path, title, thread_ts, channel_id=channel_id)
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)
    return success

async def send_step_result_to_slack(step_id: str, external_user_id: str | None = None, organization_id: str | None = None, thread_ts: str | None = None, channel_id: str | None = None, platform_type: str | None = None):
    """
    Sends a step's data to Slack, optionally in a thread.
    If channel_id is provided, sends directly to that channel (for channel mentions).
    Otherwise, opens a DM with the user.
    Prefer caller-provided routing details (external_user_id and organization_id).
    If not provided, falls back to discovering them from the latest completion
    associated with the step.
    """
    session_maker = create_async_session_factory()
    async with session_maker() as db:
        try:
            # Discover routing details only if not explicitly provided. Resolve
            # them BEFORE loading the step: the step-update hook calls this for
            # every successful step, and web runs (no chat-linked completion)
            # must exit after this one lookup rather than after loading the
            # step's widget/report graph.
            completion = None
            if external_user_id is None or organization_id is None:
                comp_stmt = (
                    select(Completion)
                    .options(lazyload("*"))
                    .where(Completion.step_id == step_id)
                    .order_by(Completion.created_at.desc())
                    .limit(1)
                )
                comp_result = await db.execute(comp_stmt)
                completion = comp_result.scalar_one_or_none()

                if not (completion and completion.external_platform in ("slack", "teams", "whatsapp", "google_chat") and completion.external_user_id):
                    logger.info("SLACK_NOTIFIER: No chat-linked completion found for step %s. Caller should supply routing details.", step_id)
                    return

            stmt = select(Step).options(
                selectinload(Step.widget).selectinload(Widget.report)
            ).where(Step.id == step_id)
            result = await db.execute(stmt)
            step = result.scalar_one_or_none()
            if not step:
                logger.info("SLACK_NOTIFIER: Could not find step with id %s", step_id)
                return

            if completion is not None:
                external_user_id = external_user_id or completion.external_user_id
                organization_id = organization_id or step.widget.report.organization_id
                platform_type = platform_type or completion.external_platform
                # Also get thread_ts from completion if not provided
                if thread_ts is None:
                    thread_ts = completion.external_thread_ts

            if not platform_type:
                logger.info("SLACK_NOTIFIER: No platform_type available for step %s", step_id)
                return

            # Reply through the instance the conversation came in on (an org can
            # hold several WhatsApp numbers); falls back to the oldest of the type.
            from app.services.outbound_platform import resolve_outbound_platform
            report = getattr(getattr(step, "widget", None), "report", None)
            platform = await resolve_outbound_platform(
                db, organization_id, platform_type,
                getattr(report, "external_platform_id", None),
            )

            if not platform:
                logger.info("SLACK_NOTIFIER: No active Slack platform for organization %s", organization_id)
                return

            adapter = PlatformAdapterFactory.create_adapter(platform)
            success = False
            data_type = step.data_model.get('type')

            # Teams / Google Chat: never send table data. The agent's final
            # text answer describes the data in-message, and neither platform
            # can take a CSV upload under app auth (Teams renders its own
            # markdown table; Chat's media upload rejects app credentials).
            # Slack gets a CSV attachment and WhatsApp a link to the report
            # (see below), not a second table in the chat.
            if data_type == "table" and platform_type in ("teams", "google_chat"):
                logger.info(
                    "SLACK_NOTIFIER: Skipping table send for step %s (%s gets data via the text answer)",
                    step_id, platform_type,
                )
                return

            # Don't send small table results — the agent's text answer already
            # describes them. Charts (sent as images) and counts (scalar
            # answers) are unaffected.
            if data_type == "table" and _step_row_count(step) < MIN_ROWS_TO_SEND:
                logger.info(
                    "SLACK_NOTIFIER: Skipping data send for step %s (%d rows < %d threshold)",
                    step_id, _step_row_count(step), MIN_ROWS_TO_SEND,
                )
                return

            if data_type == "table":
                if platform_type == "whatsapp":
                    # WhatsApp: a raw CSV is useless on a phone — send a link to
                    # the full table in BOW instead (customer request).
                    success = await _handle_step_link(adapter, db, external_user_id, step, thread_ts, channel_id)
                else:
                    success = await _handle_table_step_dm(adapter, external_user_id, step, thread_ts, channel_id)
            elif data_type == "count":
                if step.data and 'rows' in step.data and step.data['rows'] and 'columns' in step.data and step.data['columns']:
                    count_value = step.data['rows'][0].get(step.data['columns'][0].get('field', ''))
                    message = f"**{step.title or 'Count'}**: {count_value}" if platform_type == "teams" else f"*{step.title or 'Count'}*: {count_value}"
                    success = await adapter.send_dm_in_thread(external_user_id, message, thread_ts, channel_id=channel_id)
                else:
                    success = await adapter.send_dm_in_thread(external_user_id, f"I couldn't retrieve the value for '{step.title or 'Count'}'.", thread_ts, channel_id=channel_id)
            else:
                success = await _handle_chart_step_dm(adapter, db, organization_id, external_user_id, step, thread_ts, channel_id, platform_type=platform_type)

            if success:
                logger.info("SLACK_NOTIFIER: Successfully sent step data to Slack user %s", external_user_id)
            else:
                logger.warning("SLACK_NOTIFIER: Failed to send step data to Slack user %s", external_user_id)

        except Exception as e:
            logger.warning("SLACK_NOTIFIER: Error for step %s: %s", step_id, e)
            await db.rollback()
