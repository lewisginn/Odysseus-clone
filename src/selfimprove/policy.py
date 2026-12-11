"""What a queued item may produce. Anything outside the approved plan is blocked.

The queue runner calls ``check_change`` on the files an item wrote, before any
of them are tested or committed. The checks are static and deliberately
conservative; a false positive only means the owner edits the plan to say what
the item needs (for example naming a host) and approves it again.

Rules:

* only the approved files may change, and never a protected path;
* package installs (pip, npm, apt, winget, ...) are blocked unless the approved
  plan names the same install command and every package it installs;
* code may only contact hosts the plan names (``localhost`` is always fine);
* Python code may only import the standard library, the app's own packages, or
  packages already installed in this environment (so nothing needs installing);
* network modules and ``subprocess`` need the plan to say so (Python and
  JavaScript alike);
* loading code by a computed name (``importlib``, ``ctypes``, ``require(x)``)
  needs the plan to say "dynamic import", since it hides imports from these checks.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set
from urllib.parse import urlparse

from src.selfimprove.proposals import is_protected, normalize_path

CODE_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".sh", ".bat", ".cmd", ".json", ".toml",
                 ".yaml", ".yml"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal", "example.com",
               "example.org"}
NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "requests", "httpx", "aiohttp", "websockets",
                   "websocket", "smtplib", "ftplib", "telnetlib", "paramiko", "grpc", "urllib3"}
PROCESS_MODULES = {"subprocess", "pty", "multiprocessing"}
# Modules that load other code by name at run time, hiding it from the import check.
DYNAMIC_MODULES = {"importlib", "ctypes", "imp", "runpy", "pkgutil", "zipimport"}
# Builtins that run code from a string, which hides its imports the same way.
EXEC_BUILTINS = {"exec", "eval", "compile"}
EXEC_MARKER = "<exec>"
JS_SUFFIXES = {".js", ".mjs", ".cjs", ".ts"}
JS_NETWORK_MODULES = {"net", "http", "https", "http2", "dgram", "tls", "dns"}
JS_PROCESS_MODULES = {"child_process", "worker_threads", "cluster"}
_JS_MODULE_RE = re.compile(
    r"""(?:\brequire\s*\(\s*|\bimport\s*\(\s*|\bfrom\s+|\bimport\s+)["'](?:node:)?([\w@/.-]+)["']""")
_JS_FETCH_RE = re.compile(r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource)\s*\(")
_JS_DYNAMIC_RE = re.compile(r"\b(?:require|import)\s*\(\s*(?:[^\s\"'`)]|`[^`]*\$\{)")

_INSTALL_RE = re.compile(
    r"\b(?:(?:pip3?|uv|poetry|conda|pipx)\s+(?:install|add)|python\s+-m\s+pip\s+install"
    r"|npm\s+(?:i|install|add)|yarn\s+add|pnpm\s+add|apt(?:-get)?\s+install|winget\s+install"
    r"|choco(?:latey)?\s+install|brew\s+install|scoop\s+install|cargo\s+install|go\s+install)\b",
    re.I)
_URL_RE = re.compile(r"\b(?:https?|wss?|ftp)://[^\s'\"<>)\]]+", re.I)
_SHELL_RE = re.compile(r"\bos\.(?:system|popen|exec\w*|spawn\w*)\s*\(")
# String literals that point outside the repo: absolute POSIX/Windows paths, home dirs.
_OUTSIDE_PATH_RE = re.compile(
    r"""["'](?:/(?:etc|root|home|Users|usr|var|bin|sbin|boot|dev|proc|sys|tmp|opt|mnt|srv)\b[^"']*"""
    r"""|[A-Za-z]:[\\/][^"']*|~[\\/][^"']*|%(?:USERPROFILE|APPDATA|LOCALAPPDATA)%[^"']*)["']""")
_EXPANDUSER_RE = re.compile(r"\b(?:expanduser|Path\.home)\s*\(")


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def hosts_in(text: str) -> Set[str]:
    out = set()
    for url in _URL_RE.findall(text or ""):
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        if host:
            out.add(host)
    return out


def _host_allowed(host: str, plan_hosts: Set[str]) -> bool:
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return True
    return any(host == h or host.endswith("." + h) for h in plan_hosts)


def _local_packages(root: Path) -> Set[str]:
    names = set()
    for p in root.iterdir() if root.is_dir() else []:
        if p.is_dir() and not p.name.startswith("."):
            names.add(p.name)
        elif p.suffix == ".py":
            names.add(p.stem)
    return names


def _installed_modules() -> Set[str]:
    try:
        from importlib.metadata import packages_distributions
        return set(packages_distributions())
    except Exception:  # pragma: no cover - very old/odd environments
        return set()


def python_imports(text: str) -> Optional[Set[str]]:
    """Top-level module names a Python file imports; None if it doesn't parse."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "__import__":
            mods.add("__import__")
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) in EXEC_BUILTINS:
            mods.add(EXEC_MARKER)
        elif isinstance(node, ast.Attribute) and node.attr == "__import__":
            mods.add("__import__")
        elif isinstance(node, ast.Constant) and node.value == "__import__":
            mods.add("__import__")      # getattr(builtins, "__import__")
    return mods


def check_change(*, approved_files: Iterable[str], changed: Iterable[str],
                 contents: Dict[str, str], plan: str, root: Path,
                 installed: Optional[Set[str]] = None) -> List[str]:
    """Return a list of violations (empty means the change is within the plan)."""
    approved = {normalize_path(f) for f in approved_files}
    plan_n = _norm(plan)
    plan_hosts = hosts_in(plan)
    violations: List[str] = []

    for raw in changed:
        path = normalize_path(raw)
        if is_protected(path):
            violations.append(f"{path}: protected path changed")
        elif path not in approved:
            violations.append(f"{path}: not in the approved file list")

    installed = _installed_modules() if installed is None else installed
    local = _local_packages(root)
    stdlib = set(sys.stdlib_module_names)

    for raw, text in contents.items():
        path = normalize_path(raw)
        suffix = Path(path).suffix.lower()
        for m in _INSTALL_RE.finditer(text):
            missing = install_not_in_plan(m.group(0), _install_args(text, m.end()), plan_n)
            if missing:
                violations.append(f"{path}: package install not in the plan ({missing!r})")
        if suffix in CODE_SUFFIXES:
            for host in sorted(hosts_in(text)):
                if not _host_allowed(host, plan_hosts):
                    violations.append(f"{path}: contacts {host}, which the plan does not name")
            for m in _OUTSIDE_PATH_RE.finditer(text):
                literal = m.group(0)[1:-1]
                if _norm(literal) not in plan_n:
                    violations.append(f"{path}: uses a path outside the repo ({literal[:80]!r})")
            if _EXPANDUSER_RE.search(text) and "home directory" not in plan_n:
                violations.append(f"{path}: reaches into the home directory, which the plan does not mention")
            if _SHELL_RE.search(text) and "subprocess" not in plan_n and "shell" not in plan_n:
                violations.append(f"{path}: runs shell commands, which the plan does not mention")
        if suffix in JS_SUFFIXES:
            violations.extend(_check_js(path, text, plan_n, plan_hosts))
        if suffix != ".py":
            continue
        mods = python_imports(text)
        if mods is None:
            continue  # the syntax gate reports it
        if "__import__" in mods:
            violations.append(f"{path}: dynamic __import__ is not allowed")
        if EXEC_MARKER in mods and "dynamic import" not in plan_n:
            violations.append(f"{path}: runs code from a string (exec/eval/compile), "
                              "which the plan does not mention (say 'dynamic import')")
        dynamic = mods & DYNAMIC_MODULES
        if dynamic and "dynamic import" not in plan_n:
            violations.append(f"{path}: loads code by name ({', '.join(sorted(dynamic))}), "
                              "which the plan does not mention (say 'dynamic import')")
        for mod in sorted(mods - {"__import__", EXEC_MARKER}):
            if mod in stdlib or mod in local or mod == "__future__":
                pass
            elif mod not in installed:
                violations.append(f"{path}: imports {mod}, which is not installed (no installs allowed)")
        if mods & NETWORK_MODULES and not (plan_hosts or "network" in plan_n or "outbound" in plan_n):
            used = ", ".join(sorted(mods & NETWORK_MODULES))
            violations.append(f"{path}: uses network modules ({used}) but the plan names no host")
        if mods & PROCESS_MODULES and "subprocess" not in plan_n:
            used = ", ".join(sorted(mods & PROCESS_MODULES))
            violations.append(f"{path}: starts processes ({used}) but the plan does not mention subprocess")
    return violations


_ARGS_END_RE = re.compile(r"[\n`'\";|&)<>]")
_PLAN_WORD_SPLIT = re.compile(r"[\s`'\",;()]+")


def _install_args(text: str, start: int) -> List[str]:
    """The package arguments after an install verb, up to the end of that command."""
    rest = text[start:start + 300]
    end = _ARGS_END_RE.search(rest)
    words = (rest[:end.start()] if end else rest).split()
    return [w for w in words if not w.startswith("-")]


def install_not_in_plan(verb: str, args: List[str], plan_n: str) -> str:
    """'' if the plan names this install verb and every package it installs; else what is missing.

    Only the verb used to be checked, so a plan allowing ``pip install rich``
    let ``pip install anything`` through.
    """
    verb_n = _norm(verb)
    if verb_n not in plan_n:
        return " ".join([verb.strip(), *args])
    plan_words = {w.strip(".:!?") for w in _PLAN_WORD_SPLIT.split(plan_n)}
    missing = [a for a in args if a.lower().strip(".:!?") not in plan_words]
    return " ".join([verb.strip(), *missing]) if missing else ""


def js_modules(text: str) -> Set[str]:
    """Top-level module names a JS file requires or imports (``node:`` prefix dropped)."""
    out = set()
    for name in _JS_MODULE_RE.findall(text or ""):
        if name.startswith((".", "/")):
            continue
        parts = name.split("/")
        out.add("/".join(parts[:2]) if name.startswith("@") else parts[0])
    return out


def _check_js(path: str, text: str, plan_n: str, plan_hosts: Set[str]) -> List[str]:
    out: List[str] = []
    mods = js_modules(text)
    net = mods & JS_NETWORK_MODULES
    if (net or _JS_FETCH_RE.search(text)) and not (plan_hosts or "network" in plan_n or "outbound" in plan_n):
        used = ", ".join(sorted(net)) or "fetch"
        out.append(f"{path}: uses network APIs ({used}) but the plan names no host")
    proc = mods & JS_PROCESS_MODULES
    if proc and "subprocess" not in plan_n:
        out.append(f"{path}: starts processes ({', '.join(sorted(proc))}) "
                   "but the plan does not mention subprocess")
    if _JS_DYNAMIC_RE.search(text) and "dynamic import" not in plan_n:
        out.append(f"{path}: loads a module from a computed name, which the plan does not mention")
    return out
