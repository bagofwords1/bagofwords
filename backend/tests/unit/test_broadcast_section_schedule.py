"""<broadcasts> tells the agent whether each broadcast is scheduled, and how
to schedule one that isn't (schedule_broadcast, not a scheduled task)."""
from app.ai.context.sections.broadcast_section import BroadcastItem, BroadcastSection


def test_a_scheduled_broadcast_shows_its_schedule():
    out = BroadcastSection(items=[BroadcastItem(id="b1", title="Weekly", status="active",
                                                schedule="0 18 * * 4 (reruns saved queries; org timezone)")]).render()
    assert "<schedule>" in out and "0 18 * * 4 (reruns saved queries; org timezone)" in out
    assert "schedule_broadcast" not in out


def test_an_unscheduled_broadcast_points_to_schedule_broadcast():
    out = BroadcastSection(items=[BroadcastItem(id="b1", title="Weekly", status="draft")]).render()
    assert "schedule_broadcast" in out
