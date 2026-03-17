from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class StackConfig:
    language: str
    image: str
    setup_command: str | None
    test_command: str


def detect_stack(workdir: Path) -> StackConfig | None:
    """
    Auto-detect the tech stack of a cloned repository.

    Scans for well-known build/dependency files and returns the appropriate
    Docker image, setup command, and test command for that stack.

    Returns None if the stack cannot be determined.
    """

    # Python — requirements.txt / setup.py / pyproject.toml
    if (
        (workdir / "requirements.txt").exists()
        or (workdir / "setup.py").exists()
        or (workdir / "pyproject.toml").exists()
    ):
        has_requirements = (workdir / "requirements.txt").exists()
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
            test_command="PYTHONDONTWRITEBYTECODE=1 pytest -q -p no:cacheprovider",
        )

    # Node.js — package.json
    if (workdir / "package.json").exists():
        return StackConfig(
            language="node",
            image="node:20-slim",
            setup_command="npm install",
            test_command="npm test",
        )

    # Java (Maven) — pom.xml
    if (workdir / "pom.xml").exists():
        return StackConfig(
            language="java-maven",
            image="maven:3.9-eclipse-temurin-21",
            setup_command=None,
            test_command="mvn test -q",
        )

    # Java (Gradle) — build.gradle / build.gradle.kts
    if (
        (workdir / "build.gradle").exists()
        or (workdir / "build.gradle.kts").exists()
    ):
        return StackConfig(
            language="java-gradle",
            image="gradle:8-jdk21-alpine",
            setup_command=None,
            test_command="gradle test",
        )

    # Go — go.mod
    if (workdir / "go.mod").exists():
        return StackConfig(
            language="go",
            image="golang:1.22-alpine",
            setup_command="go mod download",
            test_command="go test ./...",
        )

    # Unknown
    return None
