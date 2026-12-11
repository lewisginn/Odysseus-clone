"""Fork: skills shipped by approved queue items (resources/fork_skills/).

This file is protected from queue items (it is one of their gates), so an item
cannot weaken it. It checks every fork skill in the tree and the installer.
"""

from pathlib import Path

import pytest

from services.memory.skill_format import Skill, parse_frontmatter
from services.memory.skills import SkillsManager
from src.selfimprove import skills as fork_skills
from src.selfimprove.proposals import check_files

GOOD = "---\nname: {name}\ndescription: Does {name}\nversion: 1.0.0\ncategory: dev\n---\n\n## Procedure\n\n1. Do {name}.\n"


@pytest.mark.parametrize("path", fork_skills.fork_skill_paths(), ids=lambda p: p.parent.name)
def test_every_fork_skill_is_valid(path):
    text = path.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(text)
    assert fm.get("name") == path.parent.name
    assert fm.get("description") and body.strip()
    Skill.from_markdown(text)
    assert fm["name"] not in fork_skills.upstream_skill_names()
    rel = path.relative_to(fork_skills.REPO_ROOT).as_posix()
    assert check_files("skill", [rel]) == [rel]


def test_fork_skill_names_are_unique():
    names = [p.parent.name for p in fork_skills.fork_skill_paths()]
    assert len(names) == len(set(names))


def _write(root: Path, name: str, text: str = None):
    d = root / "dev" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(text or GOOD.format(name=name), encoding="utf-8")


def test_installer_adds_updates_and_never_shadows(tmp_path):
    root = tmp_path / "fork_skills"
    _write(root, "sv-lint")
    _write(root, "web-research-fallback")          # upstream name: must be skipped
    _write(root, "broken", "not a skill")
    manager = SkillsManager(str(tmp_path / "data"))

    assert fork_skills.install_fork_skills(manager, root=root, reserved={"web-research-fallback"}) == 1
    rows = {r["name"]: r for r in manager.load_all()}
    assert set(rows) == {"sv-lint"}
    assert rows["sv-lint"]["source"] == "builtin" and rows["sv-lint"]["status"] == "published"
    assert not rows["sv-lint"].get("owner")

    assert fork_skills.install_fork_skills(manager, root=root, reserved=set()) >= 0  # idempotent
    _write(root, "sv-lint", GOOD.format(name="sv-lint").replace("Does sv-lint", "Lints SV"))
    assert fork_skills.install_fork_skills(manager, root=root, reserved={"web-research-fallback"}) == 0
    assert {r["name"]: r for r in manager.load_all()}["sv-lint"]["description"] == "Lints SV"


def test_upstream_names_are_read_from_bundled_skills():
    assert "web-research-fallback" in fork_skills.upstream_skill_names()
