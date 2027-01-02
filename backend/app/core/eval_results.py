"""What the results of an eval run add up to. Imports nothing of the app: the
chat tools load while the services are still being imported."""
from typing import Dict


def nothing_judged(status, totals) -> bool:
    """The case ran to its end, and no rule was judged: it has none, or all were
    skipped. Its status is ``pass``, but it says nothing about the agent."""
    totals = totals or {}
    return status == "pass" and not (totals.get("passed") or totals.get("failed"))


def is_unchecked(result) -> bool:
    return nothing_judged(result.status, (result.result_json or {}).get("totals"))


def summarize_results(results) -> Dict[str, int]:
    """Case counts of a run (its ``summary_json``). ``passed`` are the cases a
    rule was judged on; ``unchecked`` ended without any, which proves nothing
    and is not counted as passed. ``errors`` are cases that
    gave no verdict (provider failure, crash, timeout); ``failed`` are the ones
    whose expectations were not met; ``stopped`` are the ones a person ended."""
    results = list(results)
    statuses = [r.status for r in results]
    unchecked = sum(1 for r in results if is_unchecked(r))
    return {
        "total": len(statuses),
        "passed": sum(1 for r in results if r.status == "pass") - unchecked,
        "failed": sum(1 for s in statuses if s == "fail"),
        "errors": sum(1 for s in statuses if s == "error"),
        "stopped": sum(1 for s in statuses if s == "stopped"),
        "unchecked": unchecked,
    }


def build_test_status(run_status, summary):
    """The eval badge of a build: ``passed`` only when the run got through its
    cases and something was judged, so never for one that was stopped."""
    if run_status == "in_progress":
        return "pending"
    counts = summary or {}
    if counts.get("failed") or counts.get("errors"):
        return "failed"
    return "passed" if run_status == "success" and counts.get("passed") and not counts.get("stopped") else None


def unchecked_text(count: int) -> str:
    """For the counts told to the model or a person in English."""
    return f", {count} without checks (nothing was verified)" if count else ""
