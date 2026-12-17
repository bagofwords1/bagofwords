from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ArtifactSettingsInput(BaseModel):
    """Input schema for the artifact_settings tool.

    Reads or changes the settings of one artifact (dashboard, page, deck or
    document) of the current conversation: publish it, set who can open its
    link, schedule its refresh and who is emailed the link after each one.
    Every field but ``artifact_id`` is optional; a field left out stays as it
    is, and a call with no other field only reads the current settings.
    """

    artifact_id: str = Field(
        ...,
        description=(
            "The artifact to read or change: the artifact_id (or resource_artifact_id) "
            "that create_artifact / edit_artifact returned, or that <current_artifact> "
            "shows. It must belong to the current conversation."
        ),
    )
    publish: Optional[bool] = Field(
        default=None,
        description=(
            "true: publish the artifact's newest completed version now, so its link "
            "(/d/...) serves it to the people it is shared with. Publishing re-runs "
            "every query of the version and can take a while; the call waits for it. "
            "Publish again after editing the artifact to make the changes live."
        ),
    )
    visibility: Optional[Literal["none", "shared", "internal", "public"]] = Field(
        default=None,
        description=(
            "Who can open the published link: 'none' (only you and the artifact's "
            "editors), 'shared' (only the people named in share_with, plus anyone it "
            "was already shared with), 'internal' (every member of the organization "
            "who signs in) or 'public' (anyone with the link, no sign-in). Sharing needs a published "
            "version: pass publish=true in the same call if it has never been published. "
            "Only the owner can make an artifact public, and only if the organization "
            "allows public links. Choose 'public' only when the user explicitly asks for "
            "a public link or for anyone outside the organization to open it."
        ),
    )
    share_with: Optional[List[str]] = Field(
        default=None,
        max_length=20,
        description=(
            "Email addresses of organization members to give access to the link "
            "(added to anyone it is already shared with; nobody loses access). Only "
            "current members of the organization: an address outside it refuses the "
            "whole call and nothing changes. On an artifact visible to nobody yet this "
            "sets visibility 'shared'; on an 'internal' or 'public' one they can already "
            "open it. Opening the link does not tell them: add notify_shared=true for that."
        ),
    )
    notify_shared: Optional[bool] = Field(
        default=None,
        description=(
            "true: email the people in share_with now (the product's 'X shared a "
            "dashboard with you' email, with the link and your optional message) and "
            "show them an in-app notice. Needs share_with and a published version. "
            "Sent once, by this call; it is not a schedule."
        ),
    )
    message: Optional[str] = Field(
        default=None,
        max_length=500,
        description="A short personal note included in the notify_shared email.",
    )
    cron_schedule: Optional[str] = Field(
        default=None,
        description=(
            "Refresh the artifact's data on this schedule: a standard 5-field cron "
            "expression ('minute hour day month day_of_week'), e.g. '0 8 * * 1' = every "
            "Monday at 08:00, '0 9 * * 1-5' = weekdays at 09:00. Each refresh re-runs "
            "the artifact's queries; the page itself is not rewritten. Pass an empty "
            "string to remove the schedule (this also stops the emails). Slide decks "
            "cannot be scheduled."
        ),
    )
    notify_me: Optional[bool] = Field(
        default=None,
        description=(
            "true: email you (the current user) the artifact's link after every "
            "scheduled refresh. false: stop emailing you. Only takes effect while a "
            "schedule is set (cron_schedule)."
        ),
    )
    refresh_on_view: Optional[bool] = Field(
        default=None,
        description="true: refresh the data when someone opens the published link (at most every few minutes).",
    )
    description: Optional[str] = Field(
        default=None,
        max_length=2000,
        description="A short blurb shown to readers of the published artifact. Empty string clears it.",
    )
    slug: Optional[str] = Field(
        default=None,
        max_length=255,
        description=(
            "A readable name for the link, e.g. 'weekly-revenue' -> /d/weekly-revenue. "
            "3-80 lowercase letters, digits and hyphens. Empty string removes it. "
            "Unique across the installation."
        ),
    )


class ArtifactSettingsOutput(BaseModel):
    """Output schema for the artifact_settings tool."""

    success: bool = Field(..., description="Whether every requested change was applied.")
    artifact_id: Optional[str] = Field(default=None, description="The artifact's stable id (the one in its link).")
    title: Optional[str] = None
    mode: Optional[str] = Field(default=None, description="'page', 'slides' or 'doc'.")
    published: bool = Field(default=False, description="Whether a published version is live.")
    publish_status: Optional[str] = Field(
        default=None,
        description="State of the latest publish: 'ready', 'publishing' (still running) or 'failed'.",
    )
    publish_error: Optional[str] = None
    published_version: Optional[int] = Field(default=None, description="The version number that is live.")
    has_unpublished_changes: bool = Field(
        default=False, description="A newer completed version exists than the one that is live.",
    )
    visibility: Optional[str] = Field(default=None, description="'none', 'shared', 'internal' or 'public'.")
    url: Optional[str] = Field(
        default=None,
        description=(
            "The published link (absolute). Present once a version is published; who can "
            "open it depends on visibility."
        ),
    )
    shared_with: List[str] = Field(
        default_factory=list,
        description="Emails of the people the link is shared with by name (visibility 'shared').",
    )
    notified: List[str] = Field(
        default_factory=list, description="Emails this call sent the share email to.",
    )
    notify_failed: List[str] = Field(
        default_factory=list, description="Emails this call could not send the share email to.",
    )
    cron_schedule: Optional[str] = None
    notify_me: bool = Field(default=False, description="Whether you are emailed after each scheduled refresh.")
    refresh_on_view: Optional[bool] = None
    description: Optional[str] = None
    slug: Optional[str] = None
    changed: List[str] = Field(default_factory=list, description="What this call changed, in order.")
    notes: List[str] = Field(default_factory=list, description="Things to tell the user (not errors).")
    error: Optional[str] = Field(default=None, description="Why a requested change was not applied.")
