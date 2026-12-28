"""The files a saved step's code reads, the same on every run.

Generated code reaches its files by position (`excel_files[0].path`), and
create_data hands it either exactly the files the agent named
(`source_file_ids`) or everything the conversation had at that moment. A rerun
used to hand it every file of the conversation in no particular order, so
position 0 could be another file: the run failed, or read the wrong data.

`Step.source_files` keeps what the code was given: ``{"ids": [...], "only":
bool}``. ``only`` is true when the agent named the files, and a rerun then
passes exactly those. Otherwise a rerun passes the recorded files at the
positions they had, then any file added to the conversation since.

Files are only ever picked from what the run may already read: the context's
own files and the libraries of its agents. An id is never loaded by itself.
"""
import re
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import select

from app.ai.context.agent_files import agent_library_files, merge_files

_EXCEL_FILES = re.compile(r"\bexcel_files\b")


class SourceFileMissing(ValueError):
    """A file the step's code was written for can no longer be read."""


def source_files_record(files: Iterable[Any] | None, *, only: bool) -> dict | None:
    """What to keep on the step about the files its code was given."""
    ids = [str(f.id) for f in files or [] if getattr(f, "id", None)]
    return {"ids": ids, "only": only} if ids else None


def reads_files(code: str | None) -> bool:
    """Whether the code uses `excel_files` beyond naming it as an argument."""
    return len(_EXCEL_FILES.findall(code or "")) > 1


async def step_source_files(db, step) -> dict | None:
    """The step's record. A step saved before the column existed gets it from
    the create_data call that made it, which kept the ids the agent named."""
    if step is None:
        return None
    record = getattr(step, "source_files", None)
    if record or not reads_files(getattr(step, "code", None)):
        return record or None

    from app.models.tool_execution import ToolExecution

    arguments = (await db.execute(
        select(ToolExecution.arguments_json)
        .where(ToolExecution.created_step_id == str(step.id), ToolExecution.tool_name == "create_data")
        .order_by(ToolExecution.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    named = arguments.get("source_file_ids") if isinstance(arguments, dict) else None
    if isinstance(named, str):
        named = [named]
    if not isinstance(named, list) or not named:
        return None
    # `unchecked`: the ids are as the agent wrote them. create_data skipped
    # the ones that matched no file, so a rerun has to as well.
    return {"ids": list(dict.fromkeys(str(i) for i in named)), "only": True, "unchecked": True}


async def files_for_code(
    db, step, code: str | None, files: Iterable[Any] | None,
    data_sources: Iterable[Any] | Callable[[], Iterable[Any]] = (),
) -> list:
    """`excel_files` for a run of `code`, which is the step's or an edit of it."""
    files = list(files or [])
    if not reads_files(code):
        return files
    record = await step_source_files(db, step)
    if not record:
        return files

    ids = record["ids"]
    by_id = {str(f.id): f for f in files}
    if any(i not in by_id for i in ids):
        sources = data_sources() if callable(data_sources) else data_sources
        for f in agent_library_files(sources):
            by_id.setdefault(str(f.id), f)
    found = [by_id[i] for i in ids if i in by_id]
    if not record.get("only"):
        return merge_files(found, files)
    if not found or (len(found) < len(ids) and not record.get("unchecked")):
        # Another file in its place would be read as if it were this one.
        raise SourceFileMissing(
            "A file this query reads is no longer available in the conversation. "
            "Attach the file again and ask for the query to be rebuilt.")
    return found
