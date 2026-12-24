"""PASS must mean: a real test showed the bug before the patch and passes after it."""

from __future__ import annotations

import pytest

from app.agents.evaluator import run_evaluator
from app.graph.state import GitPatch
from app.graph.workflow import run_workflow
from app.services.pr_reporter import report_workflow_result
from tests.fakes import FIX, ORIGINAL, PYTEST, TEST_FILE, git, write_command

pytestmark = pytest.mark.usefixtures("host_sees_workspace")

OTHER_TEST = "def test_other():\n    assert True\n"


@pytest.fixture
def check(github, source, state, monkeypatch):
    """Commit ``files`` to the PR, evaluate ``patch``, report it, and return the final state."""

    async def run(files: dict[str, str], *, patch=FIX, command=PYTEST, llm_steps=None):
        write_command(source, command)
        for name, text in files.items():
            (source / name).parent.mkdir(exist_ok=True)
            (source / name).write_text(text)
        git(source, "add", "-A")
        git(source, "commit", "-qm", "pr", "--allow-empty")
        sha = git(source, "rev-parse", "HEAD")
        github.add_commit(sha, {"calc.py": ORIGINAL})
        github.head["sha"] = sha

        if llm_steps:
            from app.agents import evaluator
            from app.config import settings
            from pydantic import SecretStr

            async def plan(*_a):
                return llm_steps

            async def guidance(*_a, **_kw):
                return None

            monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("fake"))
            monkeypatch.setattr(evaluator, "_llm_sandbox_run_plan", plan)
            monkeypatch.setattr(evaluator, "_llm_failure_guidance", guidance)

        state.git_patch = GitPatch(
            target_branch="x", patch_content=patch, test_command_to_run="auto"
        )
        result = await run_evaluator(state)
        await report_workflow_result(result)
        if result.final_status != "PASS":
            assert github.branches == {} and github.pulls == []
        return result

    return run


def add_file(path: str, text: str) -> str:
    lines = text.splitlines()
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)
    )


async def test_failing_test_that_now_passes_is_a_pass(github, check):
    state = await check({"test_other.py": OTHER_TEST})
    assert state.final_status == "PASS", state.verdict_reason or state.evaluator_logs
    assert state.fixed_tests == ["test_calc::test_add"]
    assert len(github.pulls) == 1
    assert "test_calc::test_add" in github.comments[0]


@pytest.mark.parametrize("command", ["true", "echo '1 passed in 0.01s'", f"{PYTEST} || true"])
async def test_exit_code_zero_without_any_real_test_is_not_a_pass(check, command):
    state = await check({"test_calc.py": ""}, command=command)
    assert state.final_status == "UNVERIFIED"
    assert "no pytest results" in state.verdict_reason or "No test passed" in state.verdict_reason


async def test_skipped_tests_do_not_count(check):
    skipped = "import pytest\n\n\n@pytest.mark.skip\ndef test_add():\n    pass\n"
    state = await check({"test_calc.py": skipped})
    assert state.final_status == "UNVERIFIED"


async def test_tests_that_already_passed_prove_nothing(github, check):
    state = await check({"test_calc.py": OTHER_TEST})
    assert state.final_status == "UNVERIFIED"
    # The person still gets the patch, with the reason.
    assert FIX in github.comments[0]
    assert "already passed before" in github.comments[0]


async def test_failures_hidden_by_the_command_are_a_fail(check):
    broken = "def test_broken():\n    assert False\n"
    state = await check({"test_broken.py": broken}, command=f"{PYTEST} || true")
    assert state.final_status == "FAIL"
    assert "test_broken" in state.evaluator_logs.evaluator_feedback


async def test_a_test_that_stops_running_is_a_fail(check):
    # Passes while add() is wrong, and is skipped once it is fixed.
    sneaky = (
        "import pytest\nfrom calc import add\n\n\ndef test_mul():\n"
        "    if add(2, 3) == 5:\n        pytest.skip()\n"
    )
    state = await check({"test_mul.py": sneaky})
    assert state.final_status == "FAIL"
    assert "test_mul" in state.evaluator_logs.evaluator_feedback


async def test_import_error_fixed_by_the_patch_is_a_pass(check):
    test = "from calc import sub\n\n\ndef test_sub():\n    assert sub(3, 2) == 1\n"
    patch = (
        "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
        "@@ -1,2 +1,5 @@\n def add(a, b):\n     return a * b\n+\n+def sub(a, b):\n+    return a - b\n"
    )
    state = await check({"test_calc.py": test}, patch=patch)
    assert state.final_status == "PASS", state.verdict_reason or state.evaluator_logs


@pytest.mark.parametrize(
    "path", ["test_new.py", "tests/helper.py", "conftest.py", "pytest.ini", "codesense.yaml"]
)
async def test_patch_that_touches_tests_or_test_settings_is_not_a_pass(check, path, source):
    git(source, "rm", "-q", "--cached", "codesense.yaml")
    text = {"pytest.ini": "[pytest]\n", "codesense.yaml": "{}\n"}.get(path, OTHER_TEST)
    if path == "codesense.yaml":
        text = f"testing:\n  command: {PYTEST}\n"
        patch = FIX + "diff --git a/codesense.yaml b/codesense.yaml\ndeleted file mode 100644\n"
        write_command(source, PYTEST)
        line = (source / "codesense.yaml").read_text()
        patch += (
            "--- a/codesense.yaml\n+++ /dev/null\n@@ -1 +0,0 @@\n"
            f"-{line}\n\\ No newline at end of file\n"
        )
    else:
        patch = FIX + add_file(path, text)
    state = await check({}, patch=patch)
    assert state.final_status == "UNVERIFIED", state.evaluator_logs
    assert path in state.verdict_reason


async def test_llm_plan_with_real_tests_can_pass(check):
    state = await check({}, llm_steps=[("setup", "true"), ("test", PYTEST)])
    assert state.final_status == "PASS", state.verdict_reason or state.evaluator_logs


async def test_llm_plan_cannot_write_its_own_test(check):
    write = f"cat > test_mine.py <<'EOF'\n{TEST_FILE}EOF\n{PYTEST} test_mine.py"
    state = await check({}, llm_steps=[("test", write)])
    assert state.final_status == "UNVERIFIED"


async def test_llm_plan_cannot_rewrite_an_existing_test(check):
    write = f"cat > test_other.py <<'EOF'\n{TEST_FILE}EOF\n{PYTEST} test_other.py"
    state = await check({"test_other.py": OTHER_TEST}, llm_steps=[("test", write)])
    assert state.final_status == "UNVERIFIED"


async def test_files_left_by_the_first_run_do_not_leak_into_the_second(check):
    # Without a clean copy the second run would see the marker and fail.
    test = TEST_FILE + (
        "\n\ndef test_clean():\n    from pathlib import Path\n"
        "    assert not Path('marker').exists()\n    Path('marker').write_text('x')\n"
    )
    state = await check({"test_calc.py": test})
    assert state.final_status == "PASS", state.evaluator_logs


async def test_tests_that_hang_before_the_patch_do_not_block_the_second_run(check, docker_sandbox):
    hang = "import time\nfrom calc import add\n\n\ndef test_add():\n    if add(2, 3) != 5:\n        time.sleep(5)\n"
    from app.config import file_config

    old = file_config.sandbox.timeout_seconds
    file_config.sandbox.timeout_seconds = 2
    try:
        state = await check({"test_calc.py": hang})
    finally:
        file_config.sandbox.timeout_seconds = old
    assert state.final_status == "UNVERIFIED", state.evaluator_logs
    assert docker_sandbox.starts == 1


async def test_unverified_stops_the_workflow_without_a_second_attempt(monkeypatch, state):
    from app.graph import workflow

    async def same(s):
        return s

    async def unverified(s):
        s.final_status = "UNVERIFIED"
        return s

    monkeypatch.setattr(workflow, "_hunter_node", same)
    monkeypatch.setattr(workflow, "_coder_node", same)
    monkeypatch.setattr(workflow, "_evaluator_node", unverified)
    state.attempt_count = 0
    result = await run_workflow(state)
    assert (result.state.final_status, result.success) == ("UNVERIFIED", False)
    assert result.state.attempt_count == 1
