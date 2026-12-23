import hashlib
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
        except (KeyError, OverflowError, TypeError, ValueError):
            return False
        return abs(time.time() - sent_at) <= self.TIMESTAMP_TOLERANCE

    def event_id(self, headers: dict, payload: dict) -> Optional[str]:
        # The Linear-Delivery header is not signed, so a replay could change it.
        signed = {k: v for k, v in payload.items() if k != "webhookTimestamp"}
        return hashlib.sha256(json.dumps(signed, sort_keys=True).encode()).hexdigest()

    def normalize(self, headers: dict, payload: dict) -> dict:
        def obj(value) -> dict:
            return value if isinstance(value, dict) else {}

        def line(value) -> str:
            return " ".join(self._text(value).split())[:500]

        kind = line(payload.get("type")) or "event"
        action = line(payload.get("action"))
        data = obj(payload.get("data")) or obj(payload.get("issueData"))
        issue = obj(data.get("issue")) or data
        actor = obj(payload.get("actor"))

        identifier = line(issue.get("identifier"))
        title = line(issue.get("title")) or line(issue.get("name"))
        event_key = f"{kind}.{action}" if action else kind
        summary = f"Linear {event_key}"
        subject = f"{identifier} {title}".strip()
        if subject:
            summary = f"{summary}: {subject}"

        actor_name = line(actor.get("name"))
        actor_type = line(actor.get("type"))
        changed = [k for k in obj(payload.get("updatedFrom")) if k != "updatedAt"]
        fields = {
            "event": event_key,
            "issue": identifier,
            "title": title,
            "url": line(payload.get("url")) or line(data.get("url")),
            "actor": f"{actor_name} ({actor_type})" if actor_name and actor_type else actor_name or actor_type,
            "changed": line(changed),
            "state": line(data.get("state")),
            "priority": line(data.get("priorityLabel")),
            "team": line(data.get("team")),
            "project": line(data.get("project")),
            "assignee": line(data.get("assignee")),
            "labels": line(data.get("labels")),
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
