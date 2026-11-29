"""Fail when a commit on a pull request has no body.

Usage: check_commit_bodies.py BASE..HEAD

Every non-bot commit in the range needs a `type(scope): summary` subject and a
body that says what changed and why. A squash merge builds the commit on `main`
from the branch commits' messages, so a subject-only commit reaches `main` as a
bullet with no reason.

A body counts when it has at least one line that is not shaped like a
`Key: value` trailer. A `fixup!`, `squash!` or `amend!` commit still on the
branch fails: it would reach `main` as its own bullet. Merge commits fail, and
commits by a GitHub App are skipped, matched by their noreply email.
"""

from __future__ import annotations

import re
import subprocess
import sys

AUTOSQUASH_PREFIXES = ("fixup! ", "squash! ", "amend! ")

# Git treats a final paragraph made only of `Token: value` lines as trailers.
TRAILER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*:\s")

# GitHub gives an App's commits `<id>+<slug>[bot]@users.noreply.github.com`. The
# author name is free text, so only the email marks a bot.
BOT_EMAIL_RE = re.compile(
    r"^(?:\d+\+)?[A-Za-z0-9-]+\[bot\]@users\.noreply\.github\.com$"
)

TYPES = (
    "feat",
    "fix",
    "docs",
    "style",
    "refactor",
    "perf",
    "test",
    "build",
    "ci",
    "chore",
    "revert",
)
SUBJECT_RE = re.compile(rf"^(?:{'|'.join(TYPES)})\([^()\s][^()]*\)!?: \S")

# Git writes this subject itself.
REVERT_PREFIX = 'Revert "'

TEMPLATE = """\
    type(scope): what changed, in one line

    What changed, in broad strokes: the behaviour, config or doc affected.
    Why it changed: the problem, requirement or decision that forced it."""


def problem(message: str, *, merge: bool = False) -> str | None:
    """Return why a stored commit message fails, or None when it passes."""
    lines = [line.rstrip() for line in message.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return "the commit message is empty"
    subject = lines[0]
    if merge or subject.startswith("Merge "):
        return "merge commits are refused on every branch; rebase onto the base instead"
    if subject.startswith(AUTOSQUASH_PREFIXES):
        return (
            f"`{subject.split(' ', 1)[0]}` commit still on the branch; "
            "run `git rebase --autosquash origin/main` before merging"
        )
    if not SUBJECT_RE.match(subject) and not subject.startswith(REVERT_PREFIX):
        return (
            f"the subject must read `type(scope): summary`, with type one of "
            f"{', '.join(TYPES)} and a scope"
        )
    if len(lines) > 1 and lines[1].strip():
        return "the second line must be blank; the body starts on the third"
    body = [line for line in lines[1:] if line.strip()]
    if not body:
        return "the message has a subject and no body"
    if all(TRAILER_RE.match(line) for line in body):
        return (
            "every body line is a `Key: value` trailer; "
            "add a sentence that says what changed and why"
        )
    return None


def check_range(rev_range: str) -> int:
    """Check every non-bot commit in the range; return the exit code."""
    out = subprocess.run(
        ["git", "log", "--format=%H%x00%ae%x00%P%x00%B%x1e", rev_range],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        print(f"git log {rev_range} failed:\n{out.stderr}", file=sys.stderr)
        return 2
    failures = 0
    for record in out.stdout.split("\x1e"):
        record = record.lstrip("\n")
        if not record:
            continue
        sha, email, parents, message = record.split("\x00", 3)
        if BOT_EMAIL_RE.match(email):
            continue
        reason = problem(message, merge=len(parents.split()) > 1)
        if reason is not None:
            print(
                f"{sha[:10]} {message.split(chr(10), 1)[0]}\n    {reason}",
                file=sys.stderr,
            )
            failures += 1
    if failures:
        print(
            f"\n{failures} commit(s) need a new message. Write each as:\n\n{TEMPLATE}",
            file=sys.stderr,
        )
        return 1
    return 0


def main() -> int:
    """Check the commit range named on the command line."""
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    return check_range(sys.argv[1])


if __name__ == "__main__":
    sys.exit(main())
