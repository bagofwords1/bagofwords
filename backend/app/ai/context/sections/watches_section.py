from typing import List, Optional

from pydantic import BaseModel

from .base import ContextSection, xml_escape, xml_tag


class WatchItem(BaseModel):
    id: str
    title: str
    rule: str
    schedule: str
    status: str
    prompt: Optional[str] = None
    from_here: bool = False
    shared_by: Optional[str] = None


class WatchesSection(ContextSection):
    """The user's watches as they are now, for edit_watch and for questions
    about them. Earlier messages may say otherwise: a watch is started, paused
    and changed outside the conversation too."""

    tag_name = "watches"
    items: List[WatchItem] = []
    shortest_interval_minutes: Optional[int] = None

    def render(self) -> str:
        if not self.items:
            return ""
        return xml_tag(self.tag_name, "\n".join(xml_tag("watch", "\n".join(filter(None, [
            xml_tag("title", xml_escape(w.title)), xml_tag("trips_on", xml_escape(w.rule)),
            xml_tag("schedule", xml_escape(w.schedule)), xml_tag("status", w.status),
            xml_tag("runs_prompt", xml_escape(w.prompt)) if w.prompt else "",
            xml_tag("shared_by", xml_escape(w.shared_by) + " (only they can change it)") if w.shared_by else "",
        ])), {"id": w.id, **({"from_this_conversation": "true"} if w.from_here else {})}) for w in self.items),
            {"note": "current state; it replaces what earlier messages say about these watches and their limits",
             **({"shortest_interval_minutes": str(self.shortest_interval_minutes)} if self.shortest_interval_minutes else {})})
