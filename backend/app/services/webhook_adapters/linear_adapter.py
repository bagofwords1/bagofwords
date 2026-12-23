import json
import time
from typing import Optional

from .base import WebhookAdapter


class LinearAdapter(WebhookAdapter):
    """Linear webhooks.

    Linear-Signature is the hex HMAC-SHA256 of the raw body, made with a key
    Linear issues. The time to check for replay is inside the signed body
    (webhookTimestamp, Unix milliseconds).
    """

    source = "linear"
    provider_signing_key = True

    def verify_hmac(self, secret: str, raw_body: bytes, headers: dict) -> bool:
        if not self._ct_eq(headers.get("linear-signature") or "", self._hexsig(secret, raw_body)):
            return False
        try:
            sent_at = float(json.loads(raw_body)["webhookTimestamp"]) / 1000
        except (KeyError, TypeError, ValueError):
            return False
        return abs(time.time() - sent_at) <= self.TIMESTAMP_TOLERANCE

    def event_id(self, headers: dict, payload: dict) -> Optional[str]:
        return headers.get("linear-delivery") or None

    def normalize(self, headers: dict, payload: dict) -> dict:
        def obj(value) -> dict:
            return value if isinstance(value, dict) else {}

        kind = self._text(payload.get("type")) or "event"
        action = self._text(payload.get("action"))
        data = obj(payload.get("data")) or obj(payload.get("issueData"))
        issue = obj(data.get("issue")) or data
        actor = obj(payload.get("actor"))

        identifier = self._text(issue.get("identifier"))
        title = self._text(issue.get("title")) or self._text(issue.get("name"))
        event_key = f"{kind}.{action}" if action else kind
        summary = f"Linear {event_key}"
        subject = f"{identifier} {title}".strip()
        if subject:
            summary = f"{summary}: {subject}"

        actor_name = self._text(actor.get("name"))
        actor_type = self._text(actor.get("type"))
        changed = [k for k in obj(payload.get("updatedFrom")) if k != "updatedAt"]
        fields = {
            "event": event_key,
            "issue": identifier,
            "title": title[:500],
            "url": self._text(payload.get("url")) or self._text(data.get("url")),
            "actor": f"{actor_name} ({actor_type})" if actor_name and actor_type else actor_name or actor_type,
            "changed": ", ".join(changed),
            "state": self._text(data.get("state")),
            "priority": self._text(data.get("priorityLabel")),
            "team": self._text(data.get("team")),
            "project": self._text(data.get("project")),
            "assignee": self._text(data.get("assignee")),
            "labels": self._text(data.get("labels")),
            "comment": self._text(data.get("body"))[:1500],
            "description": self._text(data.get("description"))[:1500],
        }
        details = [f"{name}: {value}" for name, value in fields.items() if value]
        if not subject:
            details.append(json.dumps(payload, indent=1, default=str)[:1800])

        return {
            "summary": summary[:200],
            "details": "\n".join(details),
            "raw": payload,
            "event_key": event_key,
        }
