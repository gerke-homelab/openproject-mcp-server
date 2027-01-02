#!/usr/bin/env python3
"""Check a built image: python scripts/smoke_test_image.py IMAGE

The fake identity provider runs in a container of the same image. The server joins its
network, so nothing outside the two containers is needed.
"""

import json
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

FAKES = Path(__file__).resolve().parents[1] / "tests" / "unit" / "fake_identity.py"
IDP_PORT = 18080
IDP_PROBE = f"import socket; socket.create_connection(('127.0.0.1', {IDP_PORT}))"
MEMORY_LIMIT = "512m"
ATTACK = """
import socket, sys, time, urllib.request
chunked = sys.argv[1] == "chunked"
length = "Transfer-Encoding: chunked" if chunked else "Content-Length: 4100000"
head = "POST /register HTTP/1.1\\r\\nHost: mcp.example.com\\r\\n" + length + "\\r\\n\\r\\n"
body = b"a" * 4000000
if chunked:
    body = b"%x\\r\\n" % (len(body) + 1) + body
held = []
for _ in range(150):
    try:
        s = socket.create_connection(("127.0.0.1", 8000), timeout=10)
        held.append(s)
        s.sendall(head.encode() + body)
    except OSError:
        pass
time.sleep(2)
print(urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=10).status)
"""
PEAK = "print(int(open('/sys/fs/cgroup/memory.peak').read()) // 2**20)"
PROBE = """
import json, urllib.error, urllib.request
try:
    urllib.request.urlopen("http://127.0.0.1:8000/mcp", data=b"{}")
except urllib.error.HTTPError as e:
    print(json.dumps([e.code, e.headers.get("www-authenticate", "")]))
"""


def docker(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *arguments], check=check, capture_output=True, text=True
    )


def expect(condition: bool, what: str) -> None:
    print(f"{'ok' if condition else 'FAILED'}: {what}")
    if not condition:
        raise SystemExit(1)


def wait_for(attempt: Callable[[], subprocess.CompletedProcess]) -> None:
    for _ in range(60):
        if attempt().returncode == 0:
            return
        time.sleep(0.5)
    expect(False, "the fake identity provider answers")


def main(image: str) -> None:
    refused = docker("run", "--rm", image, check=False)
    expect(refused.returncode != 0, "the image does not start without settings")
    expect("OPENPROJECT_MCP_OIDC_ISSUER" in refused.stderr, "it names what is missing")

    tag = uuid.uuid4().hex[:8]
    idp, server = f"smoke-idp-{tag}", f"smoke-server-{tag}"
    issuer = f"http://127.0.0.1:{IDP_PORT}/application/o/openproject-mcp/"
    settings = {
        "OPENPROJECT_URL": "http://127.0.0.1:9",
        "OPENPROJECT_MCP_PUBLIC_URL": "https://mcp.example.com",
        "OPENPROJECT_MCP_OIDC_ISSUER": issuer,
        "OPENPROJECT_MCP_OIDC_CLIENT_ID": "mcp-client",
        "OPENPROJECT_MCP_OIDC_CLIENT_SECRET": uuid.uuid4().hex,
        "OPENPROJECT_MCP_OPENPROJECT_CLIENT_ID": "openproject-client",
        "OPENPROJECT_MCP_JWT_SIGNING_KEY": uuid.uuid4().hex,
    }
    try:
        docker(
            *("run", "--detach", "--name", idp, "--no-healthcheck"),
            *("--volume", f"{FAKES}:/fakes.py:ro", "--entrypoint", "python"),
            *(image, "/fakes.py", str(IDP_PORT)),
        )
        wait_for(lambda: docker("exec", idp, "python", "-c", IDP_PROBE, check=False))
        docker(
            *("run", "--detach", "--name", server, "--network", f"container:{idp}"),
            *("--read-only", "--cap-drop", "ALL"),
            *("--memory", MEMORY_LIMIT, "--memory-swap", MEMORY_LIMIT),
            *("--security-opt", "no-new-privileges"),
            *(f"--env={name}={value}" for name, value in settings.items()),
            image,
        )
        health = ""
        for _ in range(60):
            state = json.loads(docker("inspect", server).stdout)[0]["State"]
            health = state["Health"]["Status"]
            if health == "healthy" or not state["Running"]:
                break
            time.sleep(1)
        if health != "healthy":
            logs = docker("logs", server, check=False)
            print(logs.stdout[-3000:], logs.stderr[-3000:])
        expect(health == "healthy", "the healthcheck passes on a read-only root")
        user = docker("exec", server, "id", "-u").stdout.strip()
        expect(user == "10001", "it runs as UID 10001")
        status, challenge = json.loads(
            docker("exec", server, "python", "-c", PROBE).stdout
        )
        expect(
            status == 401 and "https://mcp.example.com/.well-known" in challenge,
            "a request without a login gets 401 and the metadata URL",
        )
        tools = "import importlib.util as u; print(*map(bool, map(u.find_spec, ['pytest', 'mypy'])))"
        found = docker("exec", server, "python", "-c", tools).stdout.split()
        expect(found == ["False", "False"], "it contains no development tools")
        for kind in ("declared", "chunked"):
            answer = docker(
                *("exec", idp, "python", "-c", ATTACK, kind), check=False
            ).stdout.strip()
            running = json.loads(docker("inspect", server).stdout)[0]["State"]
            expect(
                answer == "200" and running["Running"],
                f"it survives many large {kind} bodies without a login",
            )
        peak = docker("exec", server, "python", "-c", PEAK).stdout.strip()
        print(f"memory peak: {peak} MiB of {MEMORY_LIMIT}")
    finally:
        docker("rm", "--force", "--volumes", server, idp, check=False)


if __name__ == "__main__":
    main(sys.argv[1])
