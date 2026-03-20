from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class StackConfig:
    language: str
    image: str
    setup_command: str | None
    test_command: str
    subdir: str | None = None  # relative subdir if detected outside repo root (e.g. "backend")


# Subdirectory names to scan when no stack is found at the repo root.
# Backend dirs are checked first — we test logic, not UI.
_BACKEND_SUBDIRS = ["backend", "server", "api", "app", "service"]
_FRONTEND_SUBDIRS = ["frontend", "client", "web", "ui"]


def _detect_at(path: Path) -> StackConfig | None:
    """
    Detect the tech stack at a single directory level.
    Returns a StackConfig if a recognised stack is found, else None.
    """

    # Python — requirements.txt / setup.py / pyproject.toml
    if (
        (path / "requirements.txt").exists()
        or (path / "setup.py").exists()
        or (path / "pyproject.toml").exists()
    ):
        has_requirements = (path / "requirements.txt").exists()
        setup_cmd = (
            "pip install --no-cache-dir -q -r requirements.txt pytest "
            "2>/dev/null || pip install --no-cache-dir -q pytest"
            if has_requirements
            else "pip install --no-cache-dir -q pytest"
        )
        return StackConfig(
            language="python",
            image="python:3.12-slim",
            setup_command=setup_cmd,
            test_command=(
                "PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/workspace "
                "python -m pytest -q -p no:cacheprovider"
            ),
        )

    # Python fallback — e.g. LLM patch deleted or emptied requirements.txt; still a pytest repo.
    tests_dir = path / "tests"
    if tests_dir.is_dir() and any(tests_dir.rglob("*.py")):
        return StackConfig(
            language="python",
            image="python:3.12-slim",
            setup_command="pip install --no-cache-dir -q pytest",
            test_command=(
                "PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/workspace "
                "python -m pytest -q -p no:cacheprovider"
            ),
        )
    if any(path.glob("test_*.py")):
        return StackConfig(
            language="python",
            image="python:3.12-slim",
            setup_command="pip install --no-cache-dir -q pytest",
            test_command=(
                "PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/workspace "
                "python -m pytest -q -p no:cacheprovider"
            ),
        )

    # Node.js — package.json
    if (path / "package.json").exists():
        return StackConfig(
            language="node",
            image="node:20-slim",
            setup_command="npm install",
            test_command="npm test",
        )

    # Java (Maven) — pom.xml
    if (path / "pom.xml").exists():
        return StackConfig(
            language="java-maven",
            image="maven:3.9-eclipse-temurin-21",
            setup_command=None,
            test_command="mvn test -q",
        )

    # Java (Gradle) — build.gradle / build.gradle.kts
    if (path / "build.gradle").exists() or (path / "build.gradle.kts").exists():
        return StackConfig(
            language="java-gradle",
            image="gradle:8-jdk21-alpine",
            setup_command=None,
            test_command="gradle test",
        )

    # Go — go.mod
    if (path / "go.mod").exists():
        return StackConfig(
            language="go",
            image="golang:1.22-alpine",
            setup_command="go mod download",
            test_command="go test ./...",
        )

    return None



def detect_all_stacks(workdir: Path) -> list[StackConfig]:
    """
    Detect ALL tech stacks present in the repository.

    - Always scans well-known subdirectories for stacks (monorepo support).
    - If a stack is also found at the repo root, it is included first.
    - Backend dirs are checked before frontend dirs.

    Returns an empty list if no stack is found anywhere.
    """
    from dataclasses import replace

    stacks: list[StackConfig] = []

    # Always check root first
    root = _detect_at(workdir)
    if root is not None:
        stacks.append(root)

    # Always scan subdirs too — handles monorepos that also have a root stack
    root_language = root.language if root is not None else None
    for subdir_name in _BACKEND_SUBDIRS + _FRONTEND_SUBDIRS:
        subdir = workdir / subdir_name
        if subdir.is_dir():
            cfg = _detect_at(subdir)
            if cfg is not None and cfg.language != root_language:
                stacks.append(replace(cfg, subdir=subdir_name))

    return stacks
