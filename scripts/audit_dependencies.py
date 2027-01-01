"""Fail when uv.lock pins a package that has a known advisory.

Usage: audit_dependencies.py [--base REVISION]

Without `--base`, every advisory that is not accepted fails the audit. With
`--base`, only an advisory that the lock at REVISION does not have fails it, so
a new advisory in an old pin cannot block a change that did not add it.

The audit reads every locked package, for every platform and Python version.
`accepted-advisories.toml` lists the accepted advisories. Each entry needs `id`,
`package`, `reason`, `link` and `expires`; it stops counting after that date.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ACCEPTED = Path("accepted-advisories.toml")
TEXT_FIELDS = ("id", "package", "reason", "link")


@dataclass(frozen=True)
class Finding:
    """One advisory for one locked package, or a package that has no audit data."""

    package: str
    version: str
    ids: tuple[str, ...]
    detail: str

    def matches(self, other: Finding) -> bool:
        """Tell whether both are the same advisory for the same package."""
        return self.package == other.package and not set(self.ids).isdisjoint(other.ids)

    def __str__(self) -> str:
        return f"{self.package} {self.version}: {', '.join(self.ids)} ({self.detail})"


def parse_report(report: str) -> list[Finding]:
    """Read the findings from pip-audit's JSON report."""
    findings = []
    for dependency in json.loads(report)["dependencies"]:
        if "skip_reason" in dependency:
            findings.append(
                Finding(
                    dependency["name"], "", ("NOT-AUDITED",), dependency["skip_reason"]
                )
            )
            continue
        for advisory in dependency["vulns"]:
            fixes = ", ".join(advisory["fix_versions"])
            findings.append(
                Finding(
                    dependency["name"],
                    dependency["version"],
                    (advisory["id"], *sorted(advisory["aliases"])),
                    f"fixed in {fixes}" if fixes else "no fix available",
                )
            )
    return list(dict.fromkeys(findings))


def audit_lock(project: Path) -> list[Finding]:
    """Run pip-audit on every package that the project's uv.lock pins."""
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(
            [
                "uv",
                "export",
                "--quiet",
                "--frozen",
                "--all-groups",
                "--all-extras",
                "--no-emit-project",
                "--format=pylock.toml",
                f"--output-file={directory}/pylock.toml",
                f"--project={project}",
            ],
            check=True,
        )
        audit = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "--locked",
                "--format=json",
                "--progress-spinner=off",
                directory,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    if not audit.stdout.strip():
        raise RuntimeError(f"pip-audit gave no report:\n{audit.stderr}")
    return parse_report(audit.stdout)


def load_accepted(path: Path) -> list[dict[str, Any]]:
    """Read the accepted advisories; raise ValueError for an incomplete entry."""
    entries: list[dict[str, Any]] = tomllib.loads(path.read_text()).get("advisory", [])
    for entry in entries:
        name = entry.get("id", "an entry without id")
        for field in TEXT_FIELDS:
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{path}: {name} needs text in `{field}`")
        link = urlsplit(entry["link"])
        if link.scheme != "https" or not (link.hostname or "").strip():
            raise ValueError(f"{path}: `link` of {name} must be an https URL")
        if type(entry.get("expires")) is not date:
            raise ValueError(f"{path}: `expires` of {name} must be a date")
    return entries


def is_accepted(finding: Finding, accepted: list[dict[str, Any]], today: date) -> bool:
    """Tell whether an entry that has not expired accepts the finding."""
    return any(
        entry["package"] == finding.package
        and entry["id"] in finding.ids
        and today <= entry["expires"]
        for entry in accepted
    )


def lock_changed(base: str) -> bool:
    """Tell whether uv.lock differs from the base revision."""
    result = subprocess.run(
        ["git", "show", f"{base}:uv.lock"], capture_output=True, check=True
    )
    return result.stdout != Path("uv.lock").read_bytes()


def audit_base(base: str) -> list[Finding]:
    """Audit the lock of the base revision."""
    with tempfile.TemporaryDirectory() as directory:
        for name in ("pyproject.toml", "uv.lock"):
            content = subprocess.run(
                ["git", "show", f"{base}:{name}"], capture_output=True, check=True
            ).stdout
            (Path(directory) / name).write_bytes(content)
        return audit_lock(Path(directory))


def main(argv: list[str]) -> int:
    """Audit the lock in the current directory and print what was found."""
    parser = argparse.ArgumentParser(description="Audit the packages that uv.lock pins")
    parser.add_argument("--base", metavar="REVISION")
    base = parser.parse_args(argv).base

    accepted = load_accepted(ACCEPTED)
    if base is not None and not lock_changed(base):
        print(f"uv.lock is the same as in {base}; nothing to audit.")
        return 0

    today = datetime.now(UTC).date()
    findings = [
        finding
        for finding in audit_lock(Path.cwd())
        if not is_accepted(finding, accepted, today)
    ]
    known = audit_base(base) if base is not None and findings else []
    blocking = [f for f in findings if not any(f.matches(k) for k in known)]

    for finding in findings:
        print(f"{'FAIL' if finding in blocking else 'already in base'}: {finding}")
    if blocking:
        print(f"\nUpgrade the package, or accept the advisory in {ACCEPTED}.")
        return 1
    print("No advisory blocks this lock.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
