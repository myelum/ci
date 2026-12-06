import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "hygiene-gate.yml"

ALLOWED_AUTHOR = ("trykA123", "35038870+trykA123@users.noreply.github.com")
GH_DISPLAY_AUTHOR = ("trykA", "35038870+trykA123@users.noreply.github.com")
SPOOFED_WEB_AUTHOR = ("spoofed-name", "35038870+trykA123@users.noreply.github.com")
GH_WEB_COMMITTER = ("GitHub", "noreply@github.com")
DISALLOWED_AUTHOR = ("external-dev", "attacker@example.com")


def extract_hygiene_script() -> str:
    text = WORKFLOW_PATH.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
    except ModuleNotFoundError:
        yaml = None

    if yaml is not None:
        doc = yaml.safe_load(text)
        steps = doc["jobs"]["hygiene"]["steps"]
        check_step = next(s for s in steps if s.get("name") == "Check commit identity, commit-range blobs, and tracked tree")
        run_block = check_step["run"]
    else:
        run_block = text

    match = re.search(r"python3 - <<'PY'\n(.*?)\n[ \t]*PY\b", run_block, re.DOTALL)
    if not match:
        raise AssertionError("Could not extract embedded Python script from hygiene-gate.yml")
    return textwrap.dedent(match.group(1))


class HygieneGatePullRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script = extract_hygiene_script()

    def _git(
        self,
        repo: pathlib.Path,
        *args: str,
        author: tuple[str, str] = ALLOWED_AUTHOR,
        committer: tuple[str, str] | None = None,
    ) -> str:
        c_name, c_email = committer or author
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": author[0],
            "GIT_AUTHOR_EMAIL": author[1],
            "GIT_AUTHOR_DATE": "2026-12-06T14:00:00Z",
            "GIT_COMMITTER_NAME": c_name,
            "GIT_COMMITTER_EMAIL": c_email,
            "GIT_COMMITTER_DATE": "2026-12-06T14:00:00Z",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def _init_repo(self, tmpdir: str) -> tuple[pathlib.Path, str]:
        repo = pathlib.Path(tmpdir) / "repo"
        repo.mkdir()
        self._git(repo, "init", "-b", "main")
        (repo / "README.md").write_text("# demo\n", encoding="utf-8")
        self._git(repo, "add", "README.md")
        self._git(repo, "commit", "-m", "init")
        base_sha = self._git(repo, "rev-parse", "HEAD")
        return repo, base_sha

    def _commit_file(
        self,
        repo: pathlib.Path,
        rel_path: str,
        content: str,
        msg: str,
        author: tuple[str, str] = ALLOWED_AUTHOR,
        committer: tuple[str, str] | None = None,
    ) -> str:
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self._git(repo, "add", rel_path)
        self._git(repo, "commit", "-m", msg, author=author, committer=committer)
        return self._git(repo, "rev-parse", "HEAD")

    def _create_merge_commit(
        self,
        repo: pathlib.Path,
        first_parent: str,
        second_parent: str,
        *,
        author: tuple[str, str] = GH_DISPLAY_AUTHOR,
        committer: tuple[str, str] = GH_WEB_COMMITTER,
        tree_override_file: tuple[str, str] | None = None,
    ) -> str:
        self._git(repo, "checkout", "--detach", first_parent)
        self._git(
            repo,
            "merge",
            "--no-ff",
            "--no-commit",
            second_parent,
            author=author,
            committer=committer,
        )
        if tree_override_file is not None:
            rel_path, content = tree_override_file
            target = repo / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self._git(repo, "add", rel_path)
        self._git(
            repo,
            "commit",
            "-m",
            f"Merge {second_parent} into {first_parent}",
            author=author,
            committer=committer,
        )
        return self._git(repo, "rev-parse", "HEAD")

    def _run_gate(self, repo: pathlib.Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "EVENT_NAME": "pull_request",
            "PUSH_BEFORE": "",
            "DEFAULT_BRANCH": "main",
            "MAX_COMMITS": "50",
            "CHECK_PLANS": "false",
            "EXTRA_ALLOWED_USERS": "",
            "PRIVKEY_FIXTURE_PATHS": "",
            **extra_env,
        }
        return subprocess.run(
            [sys.executable, "-c", self.script],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_workflow_wires_pr_head_sha(self) -> None:
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("PR_BASE_SHA: ${{ github.event.pull_request.base.sha }}", text)
        self.assertIn("PR_HEAD_SHA: ${{ github.event.pull_request.head.sha }}", text)
        try:
            import yaml  # type: ignore
        except ModuleNotFoundError:
            return
        doc = yaml.safe_load(text)
        steps = doc["jobs"]["hygiene"]["steps"]
        check_step = next(s for s in steps if s.get("name") == "Check commit identity, commit-range blobs, and tracked tree")
        self.assertEqual(check_step["env"]["PR_BASE_SHA"], "${{ github.event.pull_request.base.sha }}")
        self.assertEqual(check_step["env"]["PR_HEAD_SHA"], "${{ github.event.pull_request.head.sha }}")

    def test_verified_synthetic_github_merge_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/clean")
            pr_head = self._commit_file(repo, "app.txt", "clean change\n", "feat: clean change")
            merge_sha = self._create_merge_commit(repo, base_sha, pr_head)

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("checked 1 commits", res.stdout)
            self.assertIn(f"skipped verified synthetic PR merge {merge_sha[:12]}", res.stdout)

    def test_direct_pr_head_checkout_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/direct")
            pr_head = self._commit_file(repo, "app.txt", "direct checkout\n", "feat: direct")

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("checked 1 commits", res.stdout)
            self.assertNotIn("skipped verified synthetic PR merge", res.stdout)

    def test_disallowed_real_commit_inside_pr_range_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/bad-real-commit")
            self._commit_file(
                repo,
                "bad.txt",
                "bad author commit\n",
                "bad commit",
                author=GH_DISPLAY_AUTHOR,
                committer=GH_DISPLAY_AUTHOR,
            )
            pr_head = self._commit_file(repo, "good.txt", "good follow-up\n", "good commit")
            self._create_merge_commit(repo, base_sha, pr_head)

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("disallowed author identity (trykA)", res.stdout + res.stderr)

    def test_spoofed_merge_wrong_committer_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/spoof-committer")
            pr_head = self._commit_file(repo, "app.txt", "clean\n", "clean")
            self._create_merge_commit(
                repo,
                base_sha,
                pr_head,
                author=GH_DISPLAY_AUTHOR,
                committer=ALLOWED_AUTHOR,
            )

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("neither PR_HEAD_SHA", res.stdout + res.stderr)

    def test_spoofed_merge_disallowed_author_email_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/spoof-email")
            pr_head = self._commit_file(repo, "app.txt", "clean\n", "clean")
            self._create_merge_commit(
                repo,
                base_sha,
                pr_head,
                author=DISALLOWED_AUTHOR,
                committer=GH_WEB_COMMITTER,
            )

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("neither PR_HEAD_SHA", res.stdout + res.stderr)

    def test_spoofed_merge_reversed_parents_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/reversed")
            pr_head = self._commit_file(repo, "app.txt", "clean\n", "clean")
            # Advance main so reversing parents produces a real non-ff 2-parent merge commit.
            self._git(repo, "checkout", "main")
            base_tip = self._commit_file(repo, "base.txt", "base advance\n", "base advance")
            self._create_merge_commit(repo, pr_head, base_tip)

            res = self._run_gate(repo, {"PR_BASE_SHA": base_tip, "PR_HEAD_SHA": pr_head})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("neither PR_HEAD_SHA", res.stdout + res.stderr)

    def test_head_ahead_of_pr_head_single_parent_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/extra-commit")
            pr_head = self._commit_file(repo, "a.txt", "first\n", "first")
            self._commit_file(repo, "b.txt", "second\n", "second")

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("neither PR_HEAD_SHA", res.stdout + res.stderr)

    def test_spoofed_merge_as_pr_head_direct_checkout_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/merge-tip")
            side = self._commit_file(repo, "side.txt", "side\n", "side")
            merge_tip = self._create_merge_commit(
                repo,
                base_sha,
                side,
                author=SPOOFED_WEB_AUTHOR,
                committer=GH_WEB_COMMITTER,
            )

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": merge_tip})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("disallowed author identity (spoofed-name)", res.stdout + res.stderr)

    def test_push_github_squash_merge_commit_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._commit_file(
                repo,
                "squashed.txt",
                "squash merge from github\n",
                "feat: squashed (#2)",
                author=GH_DISPLAY_AUTHOR,
                committer=GH_WEB_COMMITTER,
            )

            res = self._run_gate(repo, {"EVENT_NAME": "push", "PUSH_BEFORE": base_sha})
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("checked 1 commits", res.stdout)

    def test_push_local_tryka_author_without_github_committer_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._commit_file(
                repo,
                "local.txt",
                "local misconfigured author\n",
                "bad local author",
                author=GH_DISPLAY_AUTHOR,
                committer=ALLOWED_AUTHOR,
            )

            res = self._run_gate(repo, {"EVENT_NAME": "push", "PUSH_BEFORE": base_sha})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("disallowed author identity (trykA)", res.stdout + res.stderr)

    def test_push_github_committer_unknown_author_name_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._commit_file(
                repo,
                "spoof.txt",
                "spoofed web author\n",
                "spoofed",
                author=SPOOFED_WEB_AUTHOR,
                committer=GH_WEB_COMMITTER,
            )

            res = self._run_gate(repo, {"EVENT_NAME": "push", "PUSH_BEFORE": base_sha})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("disallowed author identity (spoofed-name)", res.stdout + res.stderr)

    def test_missing_pr_head_sha_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/missing-head")
            self._commit_file(repo, "app.txt", "clean\n", "clean")

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": ""})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("missing or unreachable pull_request head commit", res.stdout + res.stderr)

    def test_synthetic_merge_still_scans_head_tracked_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo, base_sha = self._init_repo(td)
            self._git(repo, "checkout", "-b", "feat/tree-scan")
            pr_head = self._commit_file(repo, "app.txt", "clean\n", "clean")
            disallowed_path = "/" + "ho" + "me/" + "notallowed/secret.txt\n"
            self._create_merge_commit(
                repo,
                base_sha,
                pr_head,
                tree_override_file=("merged_only.txt", disallowed_path),
            )

            res = self._run_gate(repo, {"PR_BASE_SHA": base_sha, "PR_HEAD_SHA": pr_head})
            self.assertNotEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("personal Linux home path detected", res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
