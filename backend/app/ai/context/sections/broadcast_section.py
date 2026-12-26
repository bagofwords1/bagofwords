"""<broadcasts> — what the agent knows about broadcasts in this conversation.

Two cases (docs/design/broadcasts-plan.md §3b):

- The conversation **started from a broadcast message** (a recipient asking a
  follow-up, in-app or by replying on Slack/email): the message they got and
  the data it was written from. That data was already sent to them, so it is
  theirs to discuss; any new query runs as them, with their own access.
- The conversation **owns broadcasts** (the author's report): their ids,
  status and last run, so the agent can revise one (create_broadcast with
  broadcast_id), run it again (run_broadcast) or schedule it
  (schedule_broadcast) instead of creating another.
"""
import json
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from .base import ContextSection, xml_escape, xml_tag


class BroadcastItem(BaseModel):
    id: str
    title: str
    status: str
    recipients_step_id: Optional[str] = None
    last_run: Optional[str] = None
    schedule: Optional[str] = None


class ReceivedBroadcast(BaseModel):
    title: str
    sender: Optional[str] = None
    sent_at: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None
    facts: Dict[str, Any] = {}
    detail_rows: Dict[str, List[Dict[str, Any]]] = {}


class BroadcastSection(ContextSection):
    tag_name = "broadcasts"

    received: Optional[ReceivedBroadcast] = None
    items: List[BroadcastItem] = []

    def render(self) -> str:
        parts: List[str] = []
        if self.received is not None:
            r = self.received
            inner = [
                xml_tag("note", "The user is asking about a broadcast message they received. Answer about THEIR "
                                "message and data below; it was already sent to them. New queries run as the user, "
                                "with their own access. Do not reveal other recipients' data."),
                xml_tag("title", xml_escape(r.title)),
            ]
            if r.sender:
                inner.append(xml_tag("from", xml_escape(r.sender)))
            if r.sent_at:
                inner.append(xml_tag("sent_at", xml_escape(r.sent_at)))
            if r.subject:
                inner.append(xml_tag("subject", xml_escape(r.subject)))
            if r.body:
                inner.append(xml_tag("message", xml_escape(r.body[:4000])))
            if r.facts:
                inner.append(xml_tag("their_data", xml_escape(json.dumps(r.facts, default=str)[:3000])))
            for step, rows in (r.detail_rows or {}).items():
                inner.append(xml_tag("their_rows", xml_escape(json.dumps(rows[:50], default=str)[:6000]), {"source": step}))
            parts.append(xml_tag("received_broadcast", "\n".join(inner)))
        for b in self.items:
            inner = [xml_tag("title", xml_escape(b.title)), xml_tag("status", b.status)]
            if b.recipients_step_id:
                inner.append(xml_tag("recipients_step_id", b.recipients_step_id))
            if b.last_run:
                inner.append(xml_tag("last_run", xml_escape(b.last_run)))
            inner.append(xml_tag("schedule", xml_escape(b.schedule) if b.schedule else
                                 "none (to send it on a schedule, use schedule_broadcast)"))
            parts.append(xml_tag("broadcast", "\n".join(inner), {"id": b.id}))
        if not parts:
            return ""
        return xml_tag(self.tag_name, "\n".join(parts))
