"""Tests for scripts/audit_dependencies.py."""

import importlib.util
import json
import subprocess
import sys
import tomllib
from datetime import date
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "audit_dependencies.py"
spec = importlib.util.spec_from_file_location("audit_dependencies", SCRIPT)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules["audit_dependencies"] = mod
spec.loader.exec_module(mod)

TODAY = date(2030, 1, 15)


def _report(*dependencies):
    return json.dumps({"dependencies": list(dependencies), "fixes": []})


def _dependency(name="pkg", advisory="PYSEC-1", aliases=(), fixes=()):
    return {
        "name": name,
        "version": "1.0",
        "vulns": [
            {"id": advisory, "aliases": list(aliases), "fix_versions": list(fixes)}
        ],
    }


def _entry(**changes):
    entry = {
        "id": "PYSEC-1",
        "package": "pkg",
        "reason": "The vulnerable function is never called.",
        "link": "https://example.com/PYSEC-1",
        "expires": date(2030, 2, 1),
    }
    entry.update(changes)
    return entry


def _write_accepted(path, **changes):
    lines = ["[[advisory]]"]
    for key, value in _entry(**changes).items():
        if value is not None:
            text = value.isoformat() if isinstance(value, date) else json.dumps(value)
            lines.append(f"{key} = {text}")
    path.write_text("\n".join(lines) + "\n")
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repo whose second commit changes the lock; returns a report setter."""

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "accepted-advisories.toml").write_text("advisory = []\n")
    for lock in ("old", "new"):
        (tmp_path / "uv.lock").write_text(lock)
        git("add", "-A")
        git("commit", "-qm", lock)
    monkeypatch.chdir(tmp_path)

    reports = {"old": _report(), "new": _report()}

    def audit(project):
        return mod.parse_report(reports[(project / "uv.lock").read_text()])

    monkeypatch.setattr(mod, "audit_lock", audit)
    return reports


def test_full_audit_fails_on_an_advisory_that_has_no_fix(repo, capsys):
    repo["new"] = _report(_dependency())

    assert mod.main([]) == 1
    output = capsys.readouterr().out
    assert "pkg 1.0: PYSEC-1" in output
    assert "no fix" in output


def test_full_audit_passes_without_advisories(repo):
    assert mod.main([]) == 0


def test_change_fails_when_it_introduces_an_advisory(repo):
    repo["new"] = _report(_dependency(fixes=["1.1"]))

    assert mod.main(["--base", "HEAD^1"]) == 1


def test_change_passes_when_the_base_has_the_same_advisory(repo, capsys):
    repo["old"] = _report(_dependency())
    repo["new"] = _report(_dependency())

    assert mod.main(["--base", "HEAD^1"]) == 0
    assert "PYSEC-1" in capsys.readouterr().out


def test_change_fails_when_another_package_gets_the_same_advisory(repo):
    repo["old"] = _report(_dependency())
    repo["new"] = _report(_dependency(), _dependency("other"))

    assert mod.main(["--base", "HEAD^1"]) == 1


def test_change_passes_when_the_advisory_id_is_only_an_alias_of_the_base(repo):
    repo["old"] = _report(_dependency(advisory="GHSA-1", aliases=["CVE-1"]))
    repo["new"] = _report(_dependency(advisory="PYSEC-1", aliases=["CVE-1"]))

    assert mod.main(["--base", "HEAD^1"]) == 0


def test_change_that_keeps_the_lock_runs_no_audit(repo, monkeypatch):
    def fail(project):
        raise AssertionError("the audit ran")

    monkeypatch.setattr(mod, "audit_lock", fail)

    assert mod.main(["--base", "HEAD"]) == 0


def test_unknown_base_revision_fails(repo):
    with pytest.raises(subprocess.CalledProcessError):
        mod.main(["--base", "no-such-revision"])


def test_package_that_cannot_be_audited_is_reported(repo, capsys):
    repo["new"] = _report({"name": "gone", "skip_reason": "not found on PyPI"})

    assert mod.main([]) == 1
    assert "gone" in capsys.readouterr().out


def test_advisory_that_the_service_lists_twice_is_reported_once():
    report = _report(
        _dependency(aliases=["CVE-1", "GHSA-1"]),
        _dependency(aliases=["GHSA-1", "CVE-1"]),
    )

    assert len(mod.parse_report(report)) == 1


@pytest.mark.parametrize("accepted_id", ["PYSEC-1", "CVE-1"])
def test_accepted_advisory_passes_by_id_or_alias(repo, accepted_id, tmp_path):
    repo["new"] = _report(_dependency(aliases=["CVE-1"]))
    _write_accepted(
        tmp_path / "accepted-advisories.toml", id=accepted_id, expires=date.max
    )

    assert mod.main([]) == 0


def test_acceptance_covers_only_the_named_package():
    (finding,) = mod.parse_report(_report(_dependency("other")))

    assert not mod.is_accepted(finding, [_entry()], TODAY)


@pytest.mark.parametrize(
    ("expires", "accepted"), [(TODAY, True), (date(2030, 1, 14), False)]
)
def test_acceptance_ends_after_its_expiry_date(expires, accepted):
    (finding,) = mod.parse_report(_report(_dependency()))

    assert mod.is_accepted(finding, [_entry(expires=expires)], TODAY) is accepted


@pytest.mark.parametrize("field", ["id", "package", "reason", "link", "expires"])
def test_acceptance_without_a_required_field_is_refused(tmp_path, field):
    path = _write_accepted(tmp_path / "accepted.toml", **{field: None})

    with pytest.raises(ValueError, match=field):
        mod.load_accepted(path)


@pytest.mark.parametrize(
    "changes",
    [
        *({field: 7} for field in ("id", "package", "reason", "link")),
        {"reason": " "},
        {"reason": False},
        {"reason": []},
        {"link": "see chat"},
        {"link": "http://example.com/PYSEC-1"},
        {"link": "https://"},
        {"link": "https:///PYSEC-1"},
        {"link": "https:// "},
        {"expires": "soon"},
    ],
    ids=str,
)
def test_acceptance_with_an_unusable_value_is_refused(tmp_path, changes):
    path = _write_accepted(tmp_path / "accepted.toml", **changes)

    with pytest.raises(ValueError, match=next(iter(changes))):
        mod.load_accepted(path)


def test_audit_without_a_report_is_an_error(tmp_path, monkeypatch):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="no network")

    monkeypatch.setattr(mod.subprocess, "run", run)

    with pytest.raises(RuntimeError, match="no network"):
        mod.audit_lock(tmp_path)


def _locked(name):
    wheel = f"https://example.com/{name}-1.0-py3-none-any.whl"
    return f"""
[[package]]
name = "{name}"
version = "1.0"
source = {{ registry = "https://example.com/simple" }}
wheels = [{{ url = "{wheel}", hash = "sha256:{"0" * 64}", size = 1 }}]
"""


def test_audit_reads_every_package_of_the_committed_lock(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "app"
version = "1.0"
requires-python = ">=3.11"
dependencies = ["runtime", "not-locked-yet"]

[project.optional-dependencies]
feature = ["inextra"]

[dependency-groups]
docs = ["ingroup"]
"""
    )
    (tmp_path / "uv.lock").write_text(
        """
version = 1
revision = 3
requires-python = ">=3.11"

[[package]]
name = "app"
version = "1.0"
source = { editable = "." }
dependencies = [
    { name = "runtime" },
    { name = "windowsonly", marker = "sys_platform == 'win32'" },
    { name = "linuxonly", marker = "sys_platform == 'linux'" },
]

[package.optional-dependencies]
feature = [{ name = "inextra" }]

[package.dev-dependencies]
docs = [{ name = "ingroup" }]
"""
        + "".join(
            _locked(name)
            for name in (
                "inextra",
                "ingroup",
                "linuxonly",
                "runtime",
                "windowsonly",
            )
        )
    )
    monkeypatch.setenv("UV_OFFLINE", "1")
    run = subprocess.run
    audited = []

    def run_all_but_pip_audit(command, **kwargs):
        if "pip_audit" not in command:
            return run(command, **kwargs)
        export = tomllib.loads((Path(command[-1]) / "pylock.toml").read_text())
        audited.extend(package["name"] for package in export["packages"])
        return subprocess.CompletedProcess(command, 0, stdout=_report(), stderr="")

    monkeypatch.setattr(mod.subprocess, "run", run_all_but_pip_audit)

    assert mod.audit_lock(tmp_path) == []
    assert sorted(audited) == [
        "inextra",
        "ingroup",
        "linuxonly",
        "runtime",
        "windowsonly",
    ]


def test_committed_acceptances_are_valid():
    mod.load_accepted(SCRIPT.parents[1] / "accepted-advisories.toml")
