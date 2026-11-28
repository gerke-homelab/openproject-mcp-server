"""Tests for scripts/check_commit_bodies.py."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_commit_bodies.py"
spec = importlib.util.spec_from_file_location("check_commit_bodies", SCRIPT)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

GOOD = (
    "ci(workflows): one ci.yml\n\nMerges lint and test.\nOne required context fewer.\n"
)


def test_subject_and_body_pass():
    assert mod.problem(GOOD) is None


def test_subject_only_fails():
    assert "no body" in mod.problem("ci(workflows): one ci.yml\n")


def test_trailer_only_body_fails():
    msg = "ci(workflows): one ci.yml\n\nSigned-off-by: A <a@example.com>\n"
    assert "trailer" in mod.problem(msg)


def test_body_with_text_and_trailer_passes():
    msg = GOOD + "\nSigned-off-by: A <a@example.com>\n"
    assert mod.problem(msg) is None


def test_body_must_start_on_third_line():
    assert "blank" in mod.problem("ci(workflows): x\nbody right away\n")


@pytest.mark.parametrize("prefix", ["fixup! ", "squash! ", "amend! "])
def test_autosquash_commit_fails(prefix):
    assert "still on the branch" in mod.problem(prefix + GOOD)


def test_subject_needs_type_and_scope():
    assert "type(scope)" in mod.problem("update things\n\nbody text\n")
    assert "type(scope)" in mod.problem("ci: no scope\n\nbody text\n")


def test_revert_subject_exempt():
    assert mod.problem('Revert "ci(x): y"\n\nThis reverts commit abc.\n') is None


def test_merge_commit_fails():
    assert "merge" in mod.problem(GOOD, merge=True)


def test_empty_message_fails():
    assert "empty" in mod.problem("\n")


@pytest.mark.parametrize(
    ("email", "is_bot"),
    [
        ("336158328+gerke-homelab-renovate[bot]@users.noreply.github.com", True),
        ("41898282+github-actions[bot]@users.noreply.github.com", True),
        ("dependabot[bot]@users.noreply.github.com", True),
        ("someone@example.com", False),
        ("evil[bot]@example.com", False),
    ],
)
def test_bot_email(email, is_bot):
    assert bool(mod.BOT_EMAIL_RE.match(email)) is is_bot


def _git(repo, *args, email="dev@example.com"):
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            f"user.email={email}",
            "-c",
            "user.name=x",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def _commit(repo, name, message, email="dev@example.com"):
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message, email=email)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(tmp_path, "base", "chore(repo): base\n\nStart.")
    return tmp_path


def run_range(repo, capsys):
    old = Path.cwd()
    try:
        os.chdir(repo)
        code = mod.check_range("main..HEAD")
    finally:
        os.chdir(old)
    return code, capsys.readouterr().err


def test_range_passes_with_bodies(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, "a", GOOD)
    code, _ = run_range(repo, capsys)
    assert code == 0


def test_range_fails_on_subject_only_commit(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, "a", GOOD)
    _commit(repo, "b", "ci(workflows): bare")
    code, err = run_range(repo, capsys)
    assert code == 1
    assert "ci(workflows): bare" in err
    assert "no body" in err


def test_range_skips_bot_commits(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(
        repo,
        "a",
        "chore(deps): bump x",
        email="1+gerke-homelab-renovate[bot]@users.noreply.github.com",
    )
    code, _ = run_range(repo, capsys)
    assert code == 0


def test_range_fails_on_leftover_fixup(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, "a", "fixup! ci(workflows): one\n\nFix.")
    code, err = run_range(repo, capsys)
    assert code == 1
    assert "fixup!" in err


def test_range_fails_on_merge_commit(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, "a", GOOD)
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "m", "chore(repo): main moves\n\nMain moves on.")
    _git(repo, "checkout", "-q", "pr")
    _git(repo, "merge", "--no-ff", "-q", "-m", "Merge main\n\nBody here.", "main")
    code, err = run_range(repo, capsys)
    assert code == 1
    assert "merge" in err


def test_bad_range_exits_2(repo, capsys):
    old = Path.cwd()
    os.chdir(repo)
    try:
        assert mod.check_range("nope..HEAD") == 2
    finally:
        os.chdir(old)


def test_main_usage(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["x"])
    assert mod.main() == 2
