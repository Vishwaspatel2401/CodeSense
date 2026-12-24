"""Decide whether a patch really fixed something, from pytest results before and after it."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

_TEST_SETTINGS = {
    "codesense.yaml",
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "setup.cfg",
    "tox.ini",
}


@dataclass(slots=True)
class CaseResult:
    outcome: Literal["passed", "failed", "skipped"]
    file: str
    classname: str
    name: str

    @property
    def label(self) -> str:
        return f"{self.classname}::{self.name}" if self.classname else self.name


# Keyed by (which command, class name, test name), so the same test run by two commands
# is compared like with like.
Results = dict[tuple[int, str, str], CaseResult]


@dataclass(slots=True)
class Verdict:
    status: Literal["PASS", "FAIL", "UNVERIFIED"]
    reason: str | None = None
    fixed_tests: list[str] = field(default_factory=list)


def is_test_path(path: str) -> bool:
    """Whether changing this file can change what the tests check, or which tests run."""
    p = PurePosixPath(path)
    return (
        p.name in _TEST_SETTINGS
        or re.fullmatch(r"test_.*\.py|.*_test\.py", p.name) is not None
        or any(part in ("test", "tests") for part in p.parts[:-1])
    )


def parse_junit(xml: bytes, command_index: int) -> Results:
    """Read a pytest ``--junitxml`` report. Raises ``ValueError`` if it is not usable."""
    text = xml.decode("utf-8")
    # The file comes from untrusted code; pytest never writes a DTD, so refuse entity tricks.
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("unexpected DTD in the test report")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"unreadable test report: {exc}") from exc

    severity = {"skipped": 0, "passed": 1, "failed": 2}
    results: Results = {}
    for case in root.iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        classname, name = case.get("classname", ""), case.get("name", "")
        key = (command_index, classname, name)
        seen = results.get(key)
        # A test can be listed twice (e.g. a teardown error); keep the worst result.
        if seen is None or severity[outcome] > severity[seen.outcome]:
            results[key] = CaseResult(outcome, case.get("file", ""), classname, name)
    return results


def _names(cases: list[CaseResult], limit: int = 10) -> str:
    labels = list(dict.fromkeys(c.label for c in cases))
    more = f" and {len(labels) - limit} more" if len(labels) > limit else ""
    return ", ".join(labels[:limit]) + more


def judge(
    before: Results,
    after: Results,
    *,
    patched_files: list[str] | None,
    repo_files: set[str],
    modified_files: set[str],
) -> Verdict:
    """
    Compare the two runs. Call only when every command exited 0 after the patch.

    ``repo_files`` are the files in the PR commit. ``modified_files`` differ from that commit
    after the second run, through the patch or through the test commands.
    """
    failed = [c for c in after.values() if c.outcome == "failed"]
    if failed:
        return Verdict("FAIL", f"Tests failed although the command exited 0: {_names(failed)}")

    lost = [
        case
        for key, case in before.items()
        if case.outcome == "passed" and (key not in after or after[key].outcome != "passed")
    ]
    if after and lost:
        return Verdict("FAIL", f"Tests passed before the patch but not after it: {_names(lost)}")

    if patched_files is None:
        return Verdict("UNVERIFIED", "The files changed by the patch could not be recorded.")
    touched = [p for p in patched_files if is_test_path(p)]
    if touched:
        return Verdict(
            "UNVERIFIED",
            f"The patch changes tests or test settings ({', '.join(touched[:10])}), "
            "so passing tests do not prove the fix.",
        )
    if not after:
        return Verdict(
            "UNVERIFIED",
            "The commands finished, but there are no pytest results to show that a test ran.",
        )
    if all(c.outcome != "passed" for c in after.values()):
        return Verdict("UNVERIFIED", "No test passed after the patch; they were all skipped.")
    if not before:
        return Verdict(
            "UNVERIFIED",
            "There are no pytest results from before the patch to compare with.",
        )

    # A test file that could not be imported is listed as one failure named after its module.
    broken_modules = {
        (key[0], c.name) for key, c in before.items() if c.outcome == "failed" and not c.classname
    }

    def failed_before(key: tuple[int, str, str]) -> bool:
        if key in before:
            return before[key].outcome == "failed"
        index, classname, _name = key
        return any(
            index == i and (classname == m or classname.startswith(m + "."))
            for i, m in broken_modules
        )

    def is_repo_test(case: CaseResult) -> bool:
        """The test must come from the PR, not from the patch or the test commands."""
        # pytest reports paths from its own root folder, which may be below the repo root.
        matches = [
            p for p in repo_files if case.file and (p == case.file or p.endswith("/" + case.file))
        ]
        return bool(matches) and not modified_files.intersection(matches)

    fixed = [
        case for key, case in after.items() if case.outcome == "passed" and failed_before(key)
    ]
    trusted = [c for c in fixed if is_repo_test(c)]
    if trusted:
        return Verdict("PASS", None, list(dict.fromkeys(c.label for c in trusted)))
    if fixed:
        return Verdict(
            "UNVERIFIED",
            "The only tests that started passing were written or changed during the run: "
            + _names(fixed),
        )
    return Verdict(
        "UNVERIFIED",
        "Every test that passes now already passed before the patch, "
        "so no test shows that the bug was fixed.",
    )
