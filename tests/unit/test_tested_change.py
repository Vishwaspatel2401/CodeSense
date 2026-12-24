"""What we commit must be the files as they were right after the patch, before tests ran."""

from __future__ import annotations

import base64

from app.agents.coder import run_coder
from app.agents.evaluator import run_evaluator
from app.config import SandboxConfig
from app.services.docker_executor import _execute_sync
from app.services.pr_reporter import report_workflow_result
from tests.fakes import FIX, FIXED, ORIGINAL, REPO, git

def run_sandbox(source, patch: str, step: str = "true"):
    return _execute_sync(
        request_id="12345678",
        bug_id="pr-7",
        repo_full_name=REPO,
        pr_number=7,
        patch_content=patch,
        test_command="auto",
        sandbox=SandboxConfig(timeout_seconds=30),
        clone_url=f"file://{source}",
        head_sha=git(source, "rev-parse", "HEAD"),
        github_token=None,
        llm_plan_steps=[("test", step)],
    )


def captured(result) -> dict:
    return {
        f.path: (f.mode, None if f.content_b64 is None else base64.b64decode(f.content_b64))
        for f in result.changed_files
    }


def test_files_written_by_the_tests_are_not_captured(docker_sandbox, source):
    result = run_sandbox(source, FIX, "echo hacked > calc.py; echo junk > report.xml")
    assert result.success, result.stdout
    assert captured(result) == {"calc.py": ("100644", FIXED)}


def test_whitespace_fallback_captures_what_was_really_applied(docker_sandbox, source):
    # Context line has a trailing space the real file lacks, so plain `git apply` refuses it.
    sloppy = FIX.replace(" def add(a, b):\n", " def add(a, b): \n")
    result = run_sandbox(source, sloppy)
    assert result.success, result.stdout
    assert captured(result) == {"calc.py": ("100644", FIXED)}


def test_new_deleted_executable_and_ignored_files(docker_sandbox, source):
    patch = (
        "diff --git a/old name.txt b/old name.txt\ndeleted file mode 100644\n"
        "--- a/old name.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-bye\n"
        "diff --git a/run.sh b/run.sh\nnew file mode 100755\n"
        "--- /dev/null\n+++ b/run.sh\n@@ -0,0 +1 @@\n+echo hi\n"
        "diff --git a/app.cfg b/app.cfg\nnew file mode 100644\n"
        "--- /dev/null\n+++ b/app.cfg\n@@ -0,0 +1 @@\n+x=1\n"
    )
    result = run_sandbox(source, patch)
    assert result.success, result.stdout
    assert captured(result) == {
        "old name.txt": ("100644", None),
        "run.sh": ("100755", b"echo hi\n"),
        "app.cfg": ("100644", b"x=1\n"),
    }


async def test_evaluator_to_draft_pr(github, state, host_sees_workspace):
    from app.graph.state import GitPatch

    state.git_patch = GitPatch(target_branch="x", patch_content=FIX, test_command_to_run="auto")
    state = await run_evaluator(state)
    assert state.final_status == "PASS", state.evaluator_logs
    await report_workflow_result(state)

    [branch] = github.branches
    assert github.files_on(branch)["calc.py"] == ("100644", FIXED)
    # File contents stay out of the job store and the dashboard API.
    assert "tested_change" not in state.model_dump()


async def test_no_llm_marker_file_never_reaches_github(github, state, host_sees_workspace, source):
    (source / "codesense.yaml").write_text("testing:\n  command: 'true'\n")
    git(source, "commit", "-qam", "always pass")
    sha = git(source, "rev-parse", "HEAD")
    github.add_commit(sha, {"calc.py": ORIGINAL})
    github.head["sha"] = sha

    state = await run_evaluator(await run_coder(state))
    await report_workflow_result(state)
    assert github.branches == {} and github.pulls == []
