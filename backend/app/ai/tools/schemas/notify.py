from typing import Optional, Literal, List
from pydantic import BaseModel, Field

# Reuse the exact attachment contract from send_email — same report-scoped refs.
from app.ai.tools.schemas.send_email import (
    EmailAttachmentSpec,
    SendEmailAttachmentResult,  # noqa: F401  (re-exported for convenience)
    EMAIL_BODY_RULES,
    EMAIL_HTML_RULES,
    EMAIL_BODY_FORMAT_RULE,
)
from app.services.notify_recipient_policy import MAX_RECIPIENTS


class NotifyInput(BaseModel):
    """Input schema for the notify tool.

    Delivers a free-form message to people in the user's organization. Each
    recipient gets an in-app notification AND, when reachable, one external nudge
    (their verified Teams/Slack, otherwise email). The requesting user is ALWAYS
    notified too, so leave ``recipients`` empty to just notify yourself.
    """

    recipients: List[str] = Field(
        default_factory=list,
        max_length=MAX_RECIPIENTS,
        description=(
            f"Email addresses of the people to notify (up to {MAX_RECIPIENTS}). Each must "
            "belong to a member (or pending invite) of the current organization, or be "
            "on an email domain the organization's admins approved for notifications — "
            "any other address is rejected and listed back in 'rejected'. You (the "
            "requesting user) are always included automatically, so leave this empty "
            "to notify only yourself. Use the address the user gave you or one already "
            "visible in context; do not guess."
        ),
    )
    subject: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description="A clear, specific subject line (also the notification title).",
    )
    body: str = Field(
        ...,
        min_length=1,
        description=(
            "The message body. Write it like a person would — short, natural, and direct. "
            "It may be delivered as an email, so the same rules apply.\n\n"
            f"{EMAIL_BODY_RULES}\n\n{EMAIL_HTML_RULES}"
        ),
    )
    body_format: Literal["text", "html"] = Field(
        default="text",
        description=EMAIL_BODY_FORMAT_RULE,
    )
    attachments: List[EmailAttachmentSpec] = Field(
        default_factory=list,
        max_length=5,
        description=(
            "Optional files to attach (max 5), referenced by visualization_id / query_id "
            "/ artifact_id / file_id from this report. Sent on the external channel "
            "(email / Teams / Slack); in-app recipients open the report to view them."
        ),
    )


class NotifyRecipientResult(BaseModel):
    """Per-recipient delivery outcome."""

    email: str
    name: Optional[str] = None
    is_self: bool = False
    external: bool = Field(
        default=False,
        description="Not a member: an address on a domain the org approved. Email only, no in-app copy.",
    )
    delivered: List[str] = Field(default_factory=list, description="Channels that succeeded, e.g. ['in_app','email'].")
    failed: List[str] = Field(default_factory=list, description="Channels that were attempted but failed.")
    error: Optional[str] = None


class NotifyOutput(BaseModel):
    """Output schema for the notify tool."""

    success: bool = Field(..., description="True if at least one recipient was reached on at least one channel.")
    subject: Optional[str] = None
    results: List[NotifyRecipientResult] = Field(default_factory=list)
    rejected: List[str] = Field(
        default_factory=list,
        description=(
            "Requested addresses that were not notified: neither a member of this org "
            "nor on a domain its admins approved for notifications."
        ),
    )
    error: Optional[str] = None
