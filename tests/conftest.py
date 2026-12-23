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

from tests.fakes import FakeDocker, FakeGitHub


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
