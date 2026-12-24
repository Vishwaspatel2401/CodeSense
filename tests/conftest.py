"""Shared test setup: no network, no paid LLM, no real tokens, no writes into the repo."""

from __future__ import annotations

import os
import tempfile

# Set before any ``app`` import: real environment variables win over a developer's ``.env``.
_tmp = tempfile.mkdtemp(prefix="codesense-tests-")
os.environ["GITHUB_TOKEN"] = "fake-token"
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["FORCE_DEMO_PATCH"] = "false"
os.environ["AGENT_IO_LOG_ENABLED"] = "false"
os.environ["JOB_STORAGE_PATH"] = os.path.join(_tmp, "storage.json")
os.environ["LOG_FILE"] = os.path.join(_tmp, "codesense.log")
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import pytest

from app.graph.state import WorkflowState
from tests.fakes import ORIGINAL, PYTEST, REPO, TEST_FILE, FakeDocker, FakeGitHub, git, write_command


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def blocked(*_args, **_kwargs):
        raise AssertionError("Test tried to use the real network")

    monkeypatch.setattr("urllib.request.urlopen", blocked)


@pytest.fixture
def github(monkeypatch, _no_network) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr("urllib.request.urlopen", fake.urlopen)
    return fake


@pytest.fixture
def docker_sandbox(monkeypatch, tmp_path) -> FakeDocker:
    fake = FakeDocker(tmp_path / "workspace")
    monkeypatch.setattr("docker.from_env", lambda: fake)
    # The log mirror base64-encodes scripts, which would hide /workspace from the fake.
    monkeypatch.setattr(
        "app.services.docker_executor._maybe_mirror_exec_for_docker_logs",
        lambda script, _log_path: script,
    )
    return fake


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "calc.py").write_bytes(ORIGINAL)
    (repo / "old name.txt").write_text("bye\n")
    (repo / ".gitignore").write_text("*.cfg\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    return repo


@pytest.fixture
def state(github, source, monkeypatch) -> WorkflowState:
    from app.config import file_config

    monkeypatch.setattr(file_config.sandbox, "setup_command", "")  # no pip in the fake
    monkeypatch.setattr(file_config.testing, "command", "true")
    write_command(source, PYTEST)
    (source / "test_calc.py").write_text(TEST_FILE)
    (source / "requirements.txt").write_text("")
    git(source, "add", "-A")
    git(source, "commit", "-qm", "config")
    sha = git(source, "rev-parse", "HEAD")
    github.add_commit(sha, {"calc.py": ORIGINAL})
    github.head.update(sha=sha, clone_url=f"file://{source}")
    return WorkflowState.model_validate(
        {
            "request_id": "12345678-abcd",
            "bug_id": "pr-7",
            "pr_number": 7,
            "repo_full_name": REPO,
            "event_name": "issue_comment",
            "attempt_count": 1,
            "target_dossier": {
                "bug_id": "pr-7",
                "primary_file": {"filepath": "calc.py"},
                "risk_level": 4,
                "hunter_analysis": "",
            },
        }
    )


@pytest.fixture
def host_sees_workspace(monkeypatch, docker_sandbox):
    """Real Docker bind-mounts the host folder; the fake keeps its own, so point reads at it."""
    from app.services import docker_executor as de

    repo = docker_sandbox.workspace / "repo"
    detect, resolve = de.detect_all_stacks, de.resolve_codesense_yaml_from_workdir
    monkeypatch.setattr(de, "detect_all_stacks", lambda _p: detect(repo))
    monkeypatch.setattr(
        de, "resolve_codesense_yaml_from_workdir", lambda _p, base: resolve(repo, base)
    )
