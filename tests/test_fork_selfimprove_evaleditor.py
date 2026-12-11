"""Fork: the eval case editor (Self-Improve -> Evals)."""

import json

import pytest

from src.selfimprove import evals as E


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    user = tmp_path / "user"
    bundled.mkdir()
    (bundled / "default.json").write_text(json.dumps({"cases": [
        {"id": "a", "prompt": "A?", "checks": [{"type": "contains", "value": "a"}]},
        {"id": "b", "prompt": "B?", "rubric": "good"},
    ]}))
    monkeypatch.setattr(E, "BUNDLED_EVALS_DIR", str(bundled))
    monkeypatch.setattr(E, "USER_EVALS_DIR", str(user))
    return bundled, user


def ids(cases):
    return [c.id for c in cases]


def test_add_override_and_delete(dirs):
    assert ids(E.load_cases()) == ["a", "b"]
    E.save_case({"id": "mine", "prompt": "Mine?", "checks": [{"type": "max_chars", "value": "300"}]})
    E.save_case({"id": "a", "prompt": "A, but stricter?", "checks": [{"type": "contains", "value": "A"}]})
    cases = {c.id: c for c in E.load_cases()}
    assert set(cases) == {"a", "b", "mine"} and cases["a"].prompt == "A, but stricter?"
    detail = {c["id"]: c for c in E.list_cases_detailed()}
    assert detail["a"]["source"] == "editor" and detail["a"]["overrides_bundled"]
    assert detail["b"]["source"] == "bundled" and not detail["b"]["overrides_bundled"]
    assert detail["mine"]["source"] == "editor" and not detail["mine"]["overrides_bundled"]

    E.delete_case("a")                                     # the bundled case comes back
    assert {c.id: c for c in E.load_cases()}["a"].prompt == "A?"
    with pytest.raises(KeyError):
        E.delete_case("b")                                 # bundled cases are never deleted


def test_switch_bundled_case_off_and_on(dirs):
    E.set_case_enabled("b", False)
    assert ids(E.load_cases()) == ["a"]
    detail = {c["id"]: c for c in E.list_cases_detailed()}
    assert detail["b"]["enabled"] is False                 # still listed, so it can come back
    E.set_case_enabled("b", True)
    assert ids(E.load_cases()) == ["a", "b"]
    with pytest.raises(KeyError):
        E.set_case_enabled("mine", False)


def test_editor_file_wins_over_other_user_files(dirs):
    _, user = dirs
    user.mkdir()
    (user / "zzz.json").write_text(json.dumps({"cases": [{"id": "a", "prompt": "from zzz", "rubric": "r"}]}))
    assert {c.id: c for c in E.load_cases()}["a"].prompt == "from zzz"
    E.save_case({"id": "a", "prompt": "from editor", "rubric": "r"})
    assert {c.id: c for c in E.load_cases()}["a"].prompt == "from editor"


@pytest.mark.parametrize("raw,msg", [
    ({"id": "../x", "prompt": "p", "rubric": "r"}, "id:"),
    ({"id": "x", "prompt": "", "rubric": "r"}, "needs 'id' and 'prompt'"),
    ({"id": "x", "prompt": "p"}, "checks or a rubric"),
    ({"id": "x", "prompt": "p", "checks": [{"type": "nope"}]}, "unknown check type"),
    ({"id": "x", "prompt": "p", "checks": [{"type": "max_chars", "value": "many"}]}, "needs a number"),
    ({"id": "x", "prompt": "p" * 5000, "rubric": "r"}, "too long"),
])
def test_save_rejects_bad_cases(dirs, raw, msg):
    with pytest.raises(ValueError, match=msg):
        E.save_case(raw)


def test_a_broken_entry_skips_only_itself(dirs):
    _, user = dirs
    user.mkdir()
    (user / E.EDITOR_FILE).write_text(json.dumps({"cases": [
        {"id": "ok", "prompt": "fine", "rubric": "r"}, {"id": "bad", "prompt": "no checks"}]}))
    assert "ok" in ids(E.load_cases()) and "bad" not in ids(E.load_cases())
