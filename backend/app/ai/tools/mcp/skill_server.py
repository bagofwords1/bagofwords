"""BOW's own skills, served over the MCP Skills extension (SEP-2640).

Each skill is a folder under ``skills/`` holding a ``SKILL.md`` (YAML
frontmatter + markdown). They teach an outside agent (Claude, Cursor...) how to
use BOW's MCP tools well. The files are static and versioned with the code, so
a skill's digest only changes when its text does.

Protocol, per the extension's beta spec:

- ``skills/list`` -> ``{resultType, skills, ttlMs, cacheScope}``; each skill is
  ``{uri, frontmatter, resources: [{uri, digest, size}]}``.
- ``skills/get {uri}`` -> ``{resultType, skill, ttlMs, cacheScope}``; an unknown
  or hidden skill is -32602.
- Files are read with ``resources/read`` at ``skill://<name>/<file>``; they are
  not listed in ``resources/list`` (the spec does not require it).

Who sees what: a skill is listed only when every tool it ``requires`` is visible
to the caller in ``tools/list`` (the same permission filter), so a member never
gets the training playbook. ``cacheScope`` is therefore ``private``.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional

import yaml

logger = logging.getLogger(__name__)

SKILLS_DIR = Path(__file__).parent / "skills"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
SKILL_URI_PREFIX = "skill://"
# Clients may cache a list or a skill for this long; edits ship with a deploy.
SKILLS_TTL_MS = 60 * 60 * 1000

# name -> tools the caller must be able to see for the skill to be listed.
SKILL_REQUIREMENTS: Dict[str, FrozenSet[str]] = {
    "bow": frozenset({"get_context", "create_data"}),
    "bow-dashboards": frozenset({"create_artifact", "edit_artifact"}),
    "bow-train": frozenset({"create_instruction", "edit_instruction"}),
}


@dataclass(frozen=True)
class SkillFile:
    uri: str
    mime_type: str
    text: str
    digest: str
    size: int


@dataclass(frozen=True)
class Skill:
    name: str
    frontmatter: Dict[str, Any]
    files: List[SkillFile] = field(default_factory=list)
    requires: FrozenSet[str] = frozenset()

    @property
    def uri(self) -> str:
        return f"{SKILL_URI_PREFIX}{self.name}/SKILL.md"

    def entry(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "frontmatter": self.frontmatter,
            "resources": [{"uri": f.uri, "digest": f.digest, "size": f.size} for f in self.files],
        }


def _parse_frontmatter(text: str) -> Dict[str, Any]:
    if not text.startswith("---\n"):
        raise ValueError("SKILL.md must start with a YAML frontmatter block")
    end = text.index("\n---", 4)
    data = yaml.safe_load(text[4:end]) or {}
    if not isinstance(data, dict):
        raise ValueError("SKILL.md frontmatter must be a mapping")
    return data


def _mime(path: Path) -> str:
    return "text/markdown" if path.suffix == ".md" else "text/plain"


@lru_cache(maxsize=1)
def load_skills() -> Dict[str, Skill]:
    """Read every skill folder once. A malformed skill is a deploy bug: fail loudly."""
    skills: Dict[str, Skill] = {}
    for folder in sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir()):
        main = folder / "SKILL.md"
        if not main.is_file():
            continue
        frontmatter = _parse_frontmatter(main.read_text(encoding="utf-8"))
        name = frontmatter.get("name")
        # The spec: the last path segment of the skill URI equals its name.
        if name != folder.name or not frontmatter.get("description"):
            raise ValueError(f"skill {folder.name}: frontmatter needs name={folder.name!r} and a description")
        files = []
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            raw = path.read_bytes()
            rel = path.relative_to(folder).as_posix()
            files.append(SkillFile(
                uri=f"{SKILL_URI_PREFIX}{name}/{rel}",
                mime_type=_mime(path),
                text=raw.decode("utf-8"),
                digest="sha256:" + hashlib.sha256(raw).hexdigest(),
                size=len(raw),
            ))
        # SKILL.md first, as clients read it first.
        files.sort(key=lambda f: (not f.uri.endswith("/SKILL.md"), f.uri))
        skills[name] = Skill(name=name, frontmatter=frontmatter, files=files,
                             requires=SKILL_REQUIREMENTS.get(name, frozenset()))
    return skills


def visible_skills(visible_tools: set[str]) -> List[Skill]:
    """The skills whose tools this caller can use, in a stable order."""
    return [s for s in load_skills().values() if s.requires <= visible_tools]


def _envelope(**body: Any) -> Dict[str, Any]:
    return {"resultType": "complete", **body, "ttlMs": SKILLS_TTL_MS, "cacheScope": "private"}


def list_result(visible_tools: set[str]) -> Dict[str, Any]:
    return _envelope(skills=[s.entry() for s in visible_skills(visible_tools)])


def get_result(uri: Any, visible_tools: set[str]) -> Optional[Dict[str, Any]]:
    """``skills/get``: None when the URI names no skill this caller can see."""
    for skill in visible_skills(visible_tools):
        if uri == skill.uri:
            return _envelope(skill=skill.entry())
    return None


def read_file(uri: str, visible_tools: set[str]) -> Optional[SkillFile]:
    """``resources/read`` of a skill file: None when unknown or not visible."""
    for skill in visible_skills(visible_tools):
        for f in skill.files:
            if f.uri == uri:
                return f
    return None


def client_wants_skills(initialize_params: Optional[dict]) -> bool:
    """Did the client opt in to the extension in ``initialize``?

    Extensions are off by default: a client declares the ones it speaks under
    ``capabilities.extensions`` and the server answers in kind.
    """
    caps = (initialize_params or {}).get("capabilities")
    exts = caps.get("extensions") if isinstance(caps, dict) else None
    return isinstance(exts, dict) and SKILLS_EXTENSION in exts


def server_instructions(visible_tools: set[str]) -> str:
    """Short guidance for every client (InitializeResult.instructions).

    Clients without the extension still get the gist; clients with it are
    pointed at the full skills.
    """
    names = [s.name for s in visible_skills(visible_tools)]
    lines = [
        "Bag of Words (BOW) answers questions about the organization's data. Never answer a data "
        "question from memory: get every number from BOW.",
        "- To answer a question, call run_completion with the user's question (keep follow-ups in the "
        "same report_id), or work step by step: create_report, get_context (read the org's instructions "
        "first), then create_data for every result. Always give the user the report_url.",
    ]
    if "bow-dashboards" in names:
        lines.append(
            "- Dashboards, decks and documents: find them with list_artifacts. create_artifact makes a new "
            "one each time; change an existing one with edit_artifact and its artifact_id, after reading "
            "it with get_artifact. Publish or share with artifact_settings, only when asked."
        )
    if "bow-train" in names:
        lines.append(
            "- To fix or teach BOW, prefer run_completion with mode 'training' (changes wait for approval) "
            "and prove the fix with evals."
        )
    if names:
        lines.append("Full guides, if your client reads MCP skills: "
                     + ", ".join(f"{SKILL_URI_PREFIX}{n}/SKILL.md" for n in names) + ".")
    return "\n".join(lines)
