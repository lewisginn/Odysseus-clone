"""scripts/fork_doctor.ps1: the read-only setup check for Windows (runs under pwsh anywhere)."""

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "fork_doctor.ps1"
PWSH = os.getenv("ODYSSEUS_TEST_PWSH") or shutil.which("pwsh")

pytestmark = pytest.mark.skipif(not PWSH, reason="PowerShell (pwsh) is not installed")


class FakeOllama(BaseHTTPRequestHandler):
    models = [{"name": "some-model:14b"}]
    loaded = [{"name": "some-model:14b", "size": 100, "size_vram": 60, "context_length": 16384}]

    def do_GET(self):
        body = {"/api/version": {"version": "0.9.0"},
                "/api/tags": {"models": self.models},
                "/api/ps": {"models": self.loaded}}.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def ollama():
    srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "work", str(r)], check=True)
    return r


def doctor(repo, ollama_url, env_text=None, extra_env=None):
    if env_text is not None:
        (repo / ".env").write_text(env_text, encoding="utf-8-sig")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ODYSSEUS_", "OLLAMA_", "AUTH_", "LOCALHOST_", "SEARXNG"))}
    env.update({"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                "SEARXNG_INSTANCE": "http://127.0.0.1:9"})   # nothing listens there
    env.update(extra_env or {})
    proc = subprocess.run([PWSH, "-NoProfile", "-File", str(SCRIPT), "-RepoRoot", str(repo),
                           "-OllamaUrl", ollama_url, "-TimeoutSec", "2", "-Json"],
                          capture_output=True, text=True, env=env, timeout=120)
    out = json.loads(proc.stdout)
    by_name = {}
    for r in out["results"]:
        by_name.setdefault(r["name"], []).append(r)
    return proc.returncode, out, by_name


def test_good_setup_reports_ok(repo, ollama):
    code, out, r = doctor(repo, ollama,
                          "﻿AUTH_ENABLED=true\nODYSSEUS_LOCAL_LLM_MIN_TIMEOUT=180\n"
                          "ODYSSEUS_OLLAMA_NUM_CTX=16384  # match ollama\n",
                          {"OLLAMA_CONTEXT_LENGTH": "16384"})
    assert code == 0, out
    assert r["ollama"][0]["status"] == "OK" and "0.9.0" in r["ollama"][0]["detail"]
    assert r["ollama models"][0]["detail"] == "some-model:14b"
    assert r["local timeout floor"][0]["status"] == "OK"
    assert r["context length"][0]["status"] == "OK"
    assert r["auth"][0]["status"] == "OK"
    assert r["git checkout"][0]["detail"] == "on branch work"
    # 60% of the model is in VRAM: warn that the rest runs on the CPU.
    assert r["loaded model"][0]["status"] == "WARN" and "60% on GPU" in r["loaded model"][0]["detail"]
    assert r["searxng"][0]["status"] == "WARN"


def test_unsafe_and_mismatched_settings_warn(repo, ollama):
    code, out, r = doctor(repo, ollama,
                          'AUTH_ENABLED="false"\nLOCALHOST_BYPASS=true\nODYSSEUS_OLLAMA_NUM_CTX=8192\n',
                          {"OLLAMA_CONTEXT_LENGTH": "16384"})
    assert code == 0
    assert r["auth"][0]["status"] == "WARN"
    assert r["localhost bypass"][0]["status"] == "WARN"
    assert r["context length"][0]["status"] == "WARN" and "8192" in r["context length"][0]["detail"]
    assert r["local timeout floor"][0]["status"] == "WARN"


def test_process_env_overrides_dotenv(repo, ollama):
    _, _, r = doctor(repo, ollama, "ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT=10\n",
                     {"ODYSSEUS_LOCAL_LLM_MIN_TIMEOUT": "240"})
    assert r["local timeout floor"][0]["detail"] == "240 s"


def test_failures_exit_nonzero(repo):
    code, out, r = doctor(repo, "http://127.0.0.1:9", "ODYSSEUS_SELFIMPROVE_SANDBOX=wsl\n")
    assert code == 1 and out["fails"] >= 2
    assert r["ollama"][0]["status"] == "FAIL"
    assert r["sandbox"][0]["status"] == "FAIL" and "none or docker" in r["sandbox"][0]["detail"]


def test_checked_out_integration_branch_fails(tmp_path, ollama):
    r = tmp_path / "repo2"
    subprocess.run(["git", "init", "-q", "-b", "selfimprove/integration", str(r)], check=True)
    code, _, res = doctor(r, ollama, "")
    assert code == 1 and res["integration branch"][0]["status"] == "FAIL"
