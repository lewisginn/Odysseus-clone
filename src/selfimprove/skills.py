"""Skills added by approved self-improvement items live in ``resources/fork_skills/``.

They are kept apart from upstream's ``resources/skills/`` so upstream's pinned
list of bundled skills stays valid, upstream merges stay painless, and a fork
skill can never replace an upstream one: a name that upstream already ships is
skipped. Installed at startup like upstream's built-ins (shared, read-only,
published), because each one was approved by the owner and passed the queue's
gates.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable, List, Optional, Set

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
FORK_SKILLS_DIR = REPO_ROOT / "resources" / "fork_skills"


def upstream_skill_names(root: Optional[Path] = None) -> Set[str]:
    from services.memory.skill_format import parse_frontmatter
    from src.constants import BUILTIN_SKILLS_DIR

    names = set()
    for path in Path(root or BUILTIN_SKILLS_DIR).rglob("SKILL.md"):
        try:
            fm, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        names.add(fm.get("name") or path.parent.name)
    return names


def fork_skill_paths(root: Optional[Path] = None) -> List[Path]:
    base = Path(root or FORK_SKILLS_DIR)
    return sorted(base.rglob("SKILL.md")) if base.is_dir() else []


def install_fork_skills(manager, *, root: Optional[Path] = None,
                        reserved: Optional[Iterable[str]] = None) -> int:
    """Install or update fork skills in the shared catalog. Returns how many were new."""
    from services.memory.builtin_skills import _SYNC_FIELDS
    from services.memory.skill_format import Skill, parse_frontmatter

    reserved = set(upstream_skill_names() if reserved is None else reserved)
    existing = {row.get("name"): row for row in manager.load_all()}
    installed = 0
    for path in fork_skill_paths(root):
        try:
            text = path.read_text(encoding="utf-8")
            fm, _ = parse_frontmatter(text)
            if fm.get("name") != path.parent.name or not fm.get("description"):
                raise ValueError("frontmatter needs name (matching its folder) and description")
            skill = Skill.from_markdown(text)
        except Exception as exc:
            logger.warning("Skipping invalid fork skill %s: %s", path, exc)
            continue
        if skill.name in reserved:
            logger.warning("Fork skill %s shadows an upstream skill; skipped", skill.name)
            continue
        skill.status, skill.confidence = "published", 1.0
        skill.owner, skill.source = "", "builtin"
        row = existing.get(skill.name)
        if row and row.get("source") != "builtin":
            logger.warning("Fork skill %s would replace a user skill; skipped", skill.name)
            continue
        desired = skill.to_dict()
        if row and not any(row.get(f) != desired.get(f) for f in _SYNC_FIELDS):
            continue
        manager.sync_builtin_skill(skill)
        if not row:
            installed += 1
        existing[skill.name] = desired
    return installed
