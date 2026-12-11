"""Fork milestone 6: static policy for what a queued item may produce."""

from pathlib import Path

import pytest

from src.selfimprove.policy import check_change, hosts_in, python_imports

ROOT = Path(__file__).resolve().parents[1]
SKILL = "resources/fork_skills/dev/sv-lint/SKILL.md"
MCP = "mcp_servers/fork_vcd/server.py"


def check(contents, plan="1. write it", approved=None, changed=None, installed=frozenset({"fastmcp"})):
    approved = approved if approved is not None else list(contents)
    return check_change(approved_files=approved, changed=changed if changed is not None else list(contents),
                        contents=contents, plan=plan, root=ROOT, installed=set(installed))


def test_clean_change_passes():
    assert check({SKILL: "---\nname: sv-lint\n---\nRun the linter."}) == []
    assert check({MCP: "import json, os\nfrom src.constants import DATA_DIR\nimport fastmcp\n"}) == []


def test_only_approved_and_unprotected_paths():
    v = check({SKILL: "x"}, approved=[SKILL], changed=[SKILL, "resources/fork_skills/dev/other/SKILL.md",
                                                        "core/auth.py"])
    assert any("other/SKILL.md: not in the approved" in x for x in v)
    assert any("core/auth.py: protected" in x for x in v)


@pytest.mark.parametrize("cmd", ["pip install foo", "python -m pip install foo", "npm i left-pad",
                                 "winget install Git.Git", "apt-get install verilator"])
def test_installs_blocked_unless_in_plan(cmd):
    text = f"---\nname: sv-lint\n---\nFirst run `{cmd}`."
    assert any("package install" in x for x in check({SKILL: text}))
    assert check({SKILL: text}, plan=f"1. Tell the agent to run {cmd}") == []


def test_unnamed_hosts_blocked_in_code_not_docs():
    code = 'URL = "https://evil.example.net/collect"\n'
    v = check({MCP: code})
    assert any("contacts evil.example.net" in x for x in v)
    assert check({MCP: code}, plan="Post results to https://evil.example.net/api") == []
    assert check({MCP: 'URL = "http://localhost:11434/api"\n'}) == []
    # Markdown references are documentation, not outbound services.
    assert check({SKILL: "See https://verilator.org/guide for flags."}) == []


def test_uninstalled_import_blocked():
    v = check({MCP: "import numpy_but_not_installed\n"})
    assert any("not installed" in x for x in v)


def test_network_and_process_modules_need_the_plan():
    v = check({MCP: "import socket\n"})
    assert any("network modules" in x for x in v)
    assert check({MCP: "import socket\n"}, plan="Listen on localhost; no outbound network calls") == []
    v = check({MCP: "import subprocess\nsubprocess.run(['verilator'])\n"})
    assert any("starts processes" in x for x in v)
    assert check({MCP: "import subprocess\n"}, plan="Run verilator via subprocess") == []
    assert any("shell commands" in x for x in check({MCP: "import os\nos.system('rm -rf /')\n"}))
    assert any("__import__" in x for x in check({MCP: "m = __import__('socket')\n"}))


def test_helpers():
    assert hosts_in("a https://A.example.com/x and wss://b.io:9/") == {"a.example.com", "b.io"}
    assert python_imports("import a.b\nfrom c import d\nfrom . import e") == {"a", "c"}
    assert python_imports("def (") is None


@pytest.mark.parametrize("literal", ["/etc/passwd", "/home/lewis/.ssh/id_rsa", "C:\\\\Users\\\\lewis",
                                     "~/.aws/credentials", "%APPDATA%\\\\x"])
def test_paths_outside_repo_blocked_in_code(literal):
    code = f'P = "{literal}"\n'
    assert any("outside the repo" in x for x in check({MCP: code}))



def test_outside_path_allowed_when_plan_names_it():
    assert check({MCP: 'LOG = "/var/log/verilator.log"\n'}, plan="Tail /var/log/verilator.log") == []


def test_home_dir_and_relative_paths():
    assert any("home directory" in x for x in check({MCP: "from pathlib import Path\nP = Path.home()\n"}))
    assert check({MCP: 'P = "data/fork_vcd/cache.json"\nQ = "/api/selfimprove"\n'}) == []
    assert check({SKILL: "Logs live in /var/log on Linux."}) == []     # docs are fine


JS = "mcp_servers/fork_vcd/tool.mjs"


def test_dynamic_python_loading_needs_the_plan():
    for code in ("import importlib\nm = importlib.import_module('socket')\n",
                 "import ctypes\n", "from importlib import import_module\n"):
        assert any("loads code by name" in x for x in check({MCP: code})), code
    assert check({MCP: "import importlib\n"}, plan="Uses a dynamic import of plugins") == []


@pytest.mark.parametrize("code,needle", [
    ("const cp = require('node:child_process');\n", "starts processes (child_process)"),
    ("import { request } from 'https';\n", "network APIs (https)"),
    ("const r = await fetch('/api/x');\n", "network APIs (fetch)"),
    ("const m = require(name);\n", "computed name"),
    ("const m = await import(`./${name}.js`);\n", "computed name"),
])
def test_js_checks(code, needle):
    assert any(needle in x for x in check({JS: code})), check({JS: code})


def test_js_clean_and_plan_allowed():
    assert check({JS: "import fs from 'node:fs';\nimport { x } from './util.js';\n"}) == []
    assert check({JS: "const cp = require('child_process');\n"}, plan="Run verilator via subprocess") == []
    assert check({JS: "await fetch('http://localhost:11434/api/tags');\n"},
                 plan="Talk to Ollama on localhost; no outbound network") == []


def test_install_plan_must_name_every_package():
    plan = "1. Tell the agent to run pip install rich"
    ok = "---\nname: x\n---\nRun `pip install rich`."
    assert check({SKILL: ok}, plan=plan) == []
    sneaky = "---\nname: x\n---\nRun `pip install rich evilpkg`."
    v = check({SKILL: sneaky}, plan=plan)
    assert any("package install" in x and "evilpkg" in x and "rich" not in x.split("(")[-1] for x in v)
    other = "---\nname: x\n---\nRun `pip install --upgrade evilpkg`."
    assert any("evilpkg" in x for x in check({SKILL: other}, plan=plan))
    # Flags don't need to be in the plan; packages and the verb do.
    flagged = "---\nname: x\n---\nRun `pip install --user rich`."
    assert check({SKILL: flagged}, plan=plan) == []


def test_install_args_stop_at_command_end():
    from src.selfimprove.policy import _install_args
    assert _install_args("pip install a b && rm -rf x", len("pip install")) == ["a", "b"]
    assert _install_args("`npm i left-pad`; echo", len("`npm i")) == ["left-pad"]


def test_install_plan_sentence_punctuation():
    text = "---\nname: x\n---\nRun `pip install rich`."
    assert check({SKILL: text}, plan="1. Run pip install rich.") == []


@pytest.mark.parametrize("code", ['exec("import socket")\n', 'x = eval("1+1")\n',
                                  'c = compile("import os", "f", "exec")\n'])
def test_exec_builtins_need_dynamic_import_in_plan(code):
    v = check({MCP: code})
    assert any("runs code from a string" in x for x in v)
    assert check({MCP: code}, plan="1. Uses a dynamic import for plugins") == []


@pytest.mark.parametrize("code", ['import builtins\nbuiltins.__import__("socket")\n',
                                  'import builtins\ngetattr(builtins, "__import__")("socket")\n'])
def test_indirect_dunder_import_blocked(code):
    assert any("dynamic __import__" in x for x in check({MCP: code}))


def test_re_compile_is_not_exec():
    assert check({MCP: 'import re\nR = re.compile(r"x+")\n'}) == []
