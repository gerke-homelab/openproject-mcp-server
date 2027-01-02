"""Ruff refuses a private client method in src/tools.

A tool that calls ``client._request`` skips the check that OpenProject stored
the values that were sent.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _ruff(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--stdin-filename=src/tools/probe.py"],
        input=f"async def probe(client, get_client):\n    return {code}\n",
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    "code",
    [
        'await client._request("POST", "/items", {})',
        'await get_client()._request("GET", "/items")',
        'await client._upload_request("/items", b"", "a", "b")',
        "client._request",
    ],
)
def test_ruff_refuses_a_private_client_method_in_a_tool(code):
    result = _ruff(code)
    assert "SLF001" in result.stdout, (
        "Ruff does not refuse a private client method in src/tools. Keep SLF001 in "
        "`select` of [tool.ruff.lint] in pyproject.toml, and do not ignore it for "
        f"src/. Ruff said:\n{result.stdout}{result.stderr}"
    )


def test_ruff_accepts_a_public_client_method_in_a_tool():
    result = _ruff("await client.get_budget(1)")
    assert result.returncode == 0, result.stdout + result.stderr
