"""Small stand-ins for GitHub's REST API and the Docker daemon."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace
from urllib import error

REPO = "me/shop"


class _Response(io.BytesIO):
    status = 200


class FakeGitHub:
    """Keeps commits as ``{path: (mode, bytes)}`` so tests can look inside a branch."""

    def __init__(self) -> None:
        self.commits: dict[str, dict] = {}
        self.trees: dict[str, dict[str, tuple[str, bytes]]] = {}
        self.blobs: dict[str, bytes] = {}
        self.branches: dict[str, str] = {}
        self.pulls: list[dict] = []
        self.comments: list[str] = []
        self.head = {"ref": "feature", "sha": "", "repo": REPO, "clone_url": ""}
        self.base_ref = "main"
        self.fail_on: dict[str, int] = {}

    # -- test helpers --
    def add_commit(self, sha: str, files: dict[str, bytes]) -> None:
        tree = f"tree-of-{sha}"
        self.trees[tree] = {p: ("100644", c) for p, c in files.items()}
        self.commits[sha] = {"tree": tree, "parents": []}

    def files_on(self, branch: str) -> dict[str, tuple[str, bytes]]:
        return self.trees[self.commits[self.branches[branch]]["tree"]]

    # -- HTTP --
    def urlopen(self, req, timeout=None):
        path = req.full_url.split("api.github.com", 1)[1].split("?")[0]
        path = path.removeprefix(f"/repos/{REPO}")
        body = json.loads(req.data) if req.data else {}
        for prefix, status in self.fail_on.items():
            if req.get_method() == "POST" and path.startswith(prefix):
                raise error.HTTPError(req.full_url, status, "nope", {}, io.BytesIO(b"{}"))
        result = self._route(req.get_method(), path, body)
        if result is None:
            raise error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"{}"))
        return _Response(json.dumps(result).encode())

    def _new_sha(self, kind: str, value: object) -> str:
        return hashlib.sha1(f"{kind}{value!r}".encode()).hexdigest()

    def _route(self, method: str, path: str, body: dict):
        if method == "GET" and re.fullmatch(r"/pulls/\d+", path):
            return {
                "head": {
                    "ref": self.head["ref"],
                    "sha": self.head["sha"],
                    "repo": {
                        "full_name": self.head["repo"],
                        "clone_url": self.head["clone_url"],
                    },
                },
                "base": {"ref": self.base_ref},
            }
        if method == "GET" and path.startswith("/git/commits/"):
            commit = self.commits.get(path.rsplit("/", 1)[1])
            return commit and {"tree": {"sha": commit["tree"]}}
        if method != "POST":
            return None
        if path == "/git/blobs":
            assert body["encoding"] == "base64"
            content = base64.b64decode(body["content"])
            sha = self._new_sha("blob", content)
            self.blobs[sha] = content
            return {"sha": sha}
        if path == "/git/trees":
            files = dict(self.trees[body["base_tree"]])
            for entry in body["tree"]:
                if entry["sha"] is None:
                    del files[entry["path"]]
                else:
                    files[entry["path"]] = (entry["mode"], self.blobs[entry["sha"]])
            if files == self.trees[body["base_tree"]]:
                return {"sha": body["base_tree"]}
            sha = self._new_sha("tree", sorted(files.items()))
            self.trees[sha] = files
            return {"sha": sha}
        if path == "/git/commits":
            sha = self._new_sha("commit", body)
            self.commits[sha] = {"tree": body["tree"], "parents": body["parents"]}
            return {"sha": sha}
        if path == "/git/refs":
            self.branches[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return {"ref": body["ref"]}
        if path == "/pulls":
            self.pulls.append(body)
            return {"number": 99, "html_url": f"https://github.com/{REPO}/pull/99"}
        if path.startswith("/issues/"):
            self.comments.append(body["body"])
            return {"html_url": "https://github.com/comment"}
        return None


class FakeDocker:
    """Runs sandbox scripts with real git in a temp folder that plays ``/workspace``."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        workspace.mkdir()
        self.images = SimpleNamespace(get=lambda _image: None)
        self.containers = SimpleNamespace(run=lambda **_kw: FakeContainer(workspace))

    def close(self) -> None:
        pass


class FakeContainer:
    id = "fake"

    def __init__(self, workspace: Path) -> None:
        self._ws = workspace
        self._execs: list[tuple] = []
        self._codes: dict[int, int] = {}
        self.client = SimpleNamespace(api=self)

    def _run(self, cmd, workdir, environment) -> tuple[int, bytes, bytes]:
        def local(text: str) -> str:
            return text.replace("/workspace", str(self._ws))

        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self._ws)}
        if isinstance(environment, dict):
            env.update(environment)
        else:
            env.update(e.split("=", 1) for e in environment or [])
        env = {k: local(v) if k not in ("PATH", "HOME") else v for k, v in env.items()}
        proc = subprocess.run(
            [local(c) for c in cmd], cwd=local(workdir), env=env, capture_output=True, timeout=30
        )
        return proc.returncode, proc.stdout, proc.stderr

    def put_archive(self, _path: str, data: bytes) -> bool:
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            tf.extractall(self._ws, filter="data")
        return True

    def exec_run(self, cmd, workdir="/workspace", environment=None, demux=False, **_kw):
        assert demux, "stdout and stderr must be kept apart"
        code, out, err = self._run(cmd, workdir, environment)
        return SimpleNamespace(exit_code=code, output=(out or None, err or None))

    # Low-level API used by _exec_sh_in_container
    def exec_create(self, _cid, cmd, workdir, environment, stdout, stderr):
        self._execs.append((cmd, workdir, environment))
        return len(self._execs) - 1

    def exec_start(self, exec_id, stream, demux):
        code, out, err = self._run(*self._execs[exec_id])
        self._codes[exec_id] = code
        yield (out, err)

    def exec_inspect(self, exec_id):
        return {"ExitCode": self._codes[exec_id]}
