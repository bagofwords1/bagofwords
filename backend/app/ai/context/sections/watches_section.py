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


class WatchesSection(ContextSection):
    """The user's watches that came from this conversation, for edit_watch."""

    tag_name = "watches"
    items: List[WatchItem] = []

    def render(self) -> str:
        if not self.items:
            return ""
        return xml_tag(self.tag_name, "\n".join(xml_tag("watch", "\n".join(filter(None, [
            xml_tag("title", xml_escape(w.title)), xml_tag("trips_on", xml_escape(w.rule)),
            xml_tag("schedule", xml_escape(w.schedule)), xml_tag("status", w.status),
            xml_tag("runs_prompt", xml_escape(w.prompt)) if w.prompt else "",
        ])), {"id": w.id}) for w in self.items))
