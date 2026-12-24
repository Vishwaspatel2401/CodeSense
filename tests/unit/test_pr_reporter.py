"""The draft PR must contain exactly the tested fix, and only exist on PASS."""

from __future__ import annotations

import base64

import pytest

from app.graph.state import WorkflowState
from app.services.pr_reporter import report_workflow_result
from tests.fakes import REPO

TESTED_SHA = "a" * 40
PATCH = (
    "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
    "@@ -1 +1 @@\n-bug\n+fixed\n"
)


def make_state(status: str = "PASS", *, patch: dict | None = None, **tested) -> WorkflowState:
    return WorkflowState.model_validate(
        {
            "request_id": "12345678-abcd",
            "bug_id": "pr-7",
            "pr_number": 7,
            "repo_full_name": REPO,
            "event_name": "issue_comment",
            "final_status": status,
            "git_patch": {
                "target_branch": "codesense/pr-7/12345678",
                "patch_content": PATCH,
                "test_command_to_run": "auto",
                **(patch or {}),
            },
            "tested_change": {
                "head_sha": TESTED_SHA,
                "head_ref": "feature",
                "head_repo_full_name": REPO,
                "files": [
                    {
                        "path": "calc.py",
                        "mode": "100644",
                        "content_b64": base64.b64encode(b"fixed\n").decode(),
                    }
                ],
                **tested,
            },
        }
    )


@pytest.fixture
def pr(github):
    github.add_commit(TESTED_SHA, {"calc.py": b"bug\n", "other.py": b"same\n"})
    github.head["sha"] = TESTED_SHA
    return github


async def test_pass_opens_draft_pr_containing_the_fix(pr):
    result = await report_workflow_result(make_state())

    [branch] = pr.branches
    assert pr.files_on(branch) == {
        "calc.py": ("100644", b"fixed\n"),
        "other.py": ("100644", b"same\n"),
    }
    [pull] = pr.pulls
    assert pull["head"] == branch
    assert pull["draft"] is True
    assert result.draft_pr_url


async def test_draft_pr_targets_the_original_pr_branch(pr):
    await report_workflow_result(make_state())
    assert pr.pulls[0]["base"] == "feature"


async def test_commit_sits_on_the_tested_commit_even_if_the_pr_moved_on(pr):
    pr.add_commit("b" * 40, {"calc.py": b"someone pushed\n"})
    pr.head["sha"] = "b" * 40

    await report_workflow_result(make_state())

    [tip] = pr.branches.values()
    assert pr.commits[tip]["parents"] == [TESTED_SHA]


async def test_deleted_files_and_modes_are_committed(pr):
    files = [
        {"path": "other.py", "mode": "100644", "content_b64": None},
        {"path": "run.sh", "mode": "100755", "content_b64": base64.b64encode(b"\x00\xff").decode()},
    ]
    await report_workflow_result(make_state(files=files))

    [branch] = pr.branches
    assert pr.files_on(branch) == {
        "calc.py": ("100644", b"bug\n"),
        "run.sh": ("100755", b"\x00\xff"),
    }


async def test_fail_only_comments(pr):
    result = await report_workflow_result(make_state("FAIL"))

    assert pr.branches == {} and pr.pulls == []
    assert result.draft_pr_url is None
    assert len(pr.comments) == 1


@pytest.mark.parametrize("status", ["PASS", "UNVERIFIED"])
async def test_placeholder_patch_is_never_proposed(pr, status):
    await report_workflow_result(make_state(status, patch={"is_placeholder": True}))

    assert pr.branches == {} and pr.pulls == []
    assert "placeholder" in pr.comments[0]


async def test_fork_pr_gets_the_patch_as_a_comment(pr):
    await report_workflow_result(make_state(head_repo_full_name="stranger/shop"))

    assert pr.branches == {} and pr.pulls == []
    assert PATCH in pr.comments[0]


@pytest.mark.parametrize("step", ["/git/blobs", "/git/trees", "/git/commits"])
async def test_failed_commit_leaves_no_branch_or_pr(pr, step):
    pr.fail_on[step] = 403
    await report_workflow_result(make_state())

    assert pr.branches == {} and pr.pulls == []
    assert "403" in pr.comments[0]


async def test_patch_that_changes_nothing_opens_no_pr(pr):
    same = [{"path": "calc.py", "mode": "100644", "content_b64": base64.b64encode(b"bug\n").decode()}]
    await report_workflow_result(make_state(files=same))
    assert pr.branches == {} and pr.pulls == []


async def test_comment_never_mentions_the_bot_and_retriggers_it(pr):
    patch = {"patch_content": PATCH.replace("fixed", "ask @CodeSense")}
    await report_workflow_result(make_state(patch=patch, head_repo_full_name="stranger/shop"))
    assert len(pr.comments) == 1
    assert "@codesense" not in pr.comments[0].lower()
