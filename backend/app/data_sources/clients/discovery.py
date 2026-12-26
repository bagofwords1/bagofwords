"""Shared completeness contract for catalog discovery (tables, files and tools)."""
from dataclasses import dataclass, field
from typing import Any
from app.errors import AppError, ErrorCode


class IncompleteDiscoveryError(AppError):
    """The last successful catalog must be retained, without any reconciliation."""

    def __init__(self, message=None):
        super().__init__(ErrorCode.CATALOG_DISCOVERY_INCOMPLETE, message,
                         status_code=503)


@dataclass
class DiscoveryResult:
    items: list[Any]
    complete: bool = True
    failures: list[str] = field(default_factory=list)


class ValidatedDiscovery(list):
    """A snapshot validated once by an adapter or its consuming service.

    Keep explicit completeness separate from legacy successful list returns:
    only an explicit result can authorize emptying an existing catalog.
    """

    def __init__(self, items, *, explicit_complete=False, unprobed_dataset_ids=()):
        super().__init__(items)
        self.explicit_complete = explicit_complete
        # Semantic models whose access this crawl did not settle (Power BI's
        # item-shared probe): a per-user catalog keeps their entries as they
        # were. Travels with the snapshot when it is reused for other agents.
        self.unprobed_dataset_ids = frozenset(str(d) for d in unprobed_dataset_ids or ())


def reject_unconfirmed_empty(result, *, has_existing):
    if has_existing and not result and not getattr(result, "explicit_complete", False):
        raise IncompleteDiscoveryError(
            "Empty discovery did not confirm completeness; previous catalog retained"
        )


class DiscoveryClient:
    """Clients may recover with a fallback, but must report any missing coverage.

    Optional enrichment failures need not mark discovery incomplete when the
    authoritative item/column listing still succeeds. Reset per invocation;
    never use global flags because different connections crawl concurrently.
    """

    def reset_discovery(self):
        self._discovery_failures = []

    def mark_discovery_incomplete(self, scope: str, reason=None):
        """Record that `scope` could not be read, so nothing is published.

        `reason` is what went wrong: the exception, or a sentence. It is shown
        to the admin with the scope (credentials masked), so that "the catalog
        could not be read" comes with why. Without it the reason exists only
        in the server log, which the person looking at the failed run does not
        have.
        """
        if not hasattr(self, "_discovery_failures"):
            self._discovery_failures = []
        label = str(scope)
        detail = _reason_text(reason)
        if detail and detail not in label:
            label = f"{label}: {detail}"
        if label not in self._discovery_failures:
            self._discovery_failures.append(label)


def _reason_text(reason) -> str:
    """One safe line for why a part of the catalog could not be read."""
    if reason is None or reason == "":
        return ""
    try:
        from app.errors.redact import sanitize_user_message, user_facing_error

        if isinstance(reason, BaseException):
            return user_facing_error(reason, max_len=300)
        return sanitize_user_message(reason, max_len=300)
    except Exception:
        return ""


def require_complete_discovery(client, result):
    """Validate before *any* catalog/overlay writes, including async overrides.

    Unread parts (``unindexed_table_prefixes``) and unread entry types
    (``unindexed_entry_types``, e.g. routines) are not fatal: the refresh keeps
    their existing entries and selections and still refreshes the rest.
    The same holds for a semantic model the client names in its diagnostics
    and also reports as an unread part. A model reported only as a diagnostic
    has no such scoped signal, so it still blocks publication; its name is
    surfaced in the error so access can be fixed.
    """
    if isinstance(result, ValidatedDiscovery):
        return result
    explicit_complete = isinstance(result, DiscoveryResult) and result.complete
    # Consume the failures so a reused client never carries them into a later run.
    failures = list(getattr(client, "_discovery_failures", None) or [])
    if hasattr(client, "_discovery_failures"):
        client._discovery_failures = []
    if isinstance(result, DiscoveryResult):
        if not result.complete or result.failures:
            failures.extend(result.failures or ["incomplete catalog"])
        items = result.items
    else:
        items = result
    if items is None:
        failures.append("no catalog snapshot returned")
    diagnostics = getattr(client, "discovery_diagnostics", None) or []
    if diagnostics:
        try:
            kept = {str(p) for p in (client.unindexed_table_prefixes() or [])}
        except Exception:
            kept = set()
        names = [
            str((d.get("datasetName") or d.get("name") or "?") if isinstance(d, dict) else d)
            for d in diagnostics
        ]
        blocking = [n for n in names if n not in kept]
        if blocking:
            failures.append("unreadable semantic models: " + ", ".join(blocking[:5]))
    if failures:
        # Scope labels and model names, not raw provider responses/credentials,
        # belong in the surfaced message.
        raise IncompleteDiscoveryError(
            "Catalog discovery incomplete; previous catalog retained (" + "; ".join(failures[:5]) + ")"
        )
    return ValidatedDiscovery(items, explicit_complete=explicit_complete,
                              unprobed_dataset_ids=_unprobed_dataset_ids(client))


def _unprobed_dataset_ids(client) -> tuple:
    getter = getattr(type(client), "unprobed_dataset_ids", None)
    if not callable(getter):
        return ()
    try:
        ids = getter(client)
    except Exception:
        return ()
    return tuple(ids) if isinstance(ids, (list, tuple, set, frozenset)) else ()
