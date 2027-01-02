"""Start the real HTTP server as a process, and drive it like a user's MCP client."""

import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
from fake_identity import (
    MCP_CLIENT,
    OPENPROJECT_CLIENT,
    FakeIdentityProvider,
    FakeOpenProject,
)
from fastmcp import Client
from fastmcp.client.auth import OAuth
from key_value.aio.stores.memory import MemoryStore
from mcp.shared.auth import AuthorizationCodeResult

GITHUB_WORKFLOW = "octo/repo/.github/workflows/agent.yml@refs/heads/main"
REPO = Path(__file__).resolve().parents[2]
START = "from src.server import main; main()"
FAST_PINGS = """
from sse_starlette.sse import EventSourceResponse
EventSourceResponse.DEFAULT_PING_INTERVAL = 1
"""
GITHUB_KEYS_FROM_ENVIRONMENT = """
import os
from src import github_actions
github_actions.GITHUB_JWKS_URI = os.environ["TEST_GITHUB_JWKS_URI"]
"""
CLAUDE_CLIENTS = {
    "https://claude.ai/oauth/claude-code-client-metadata": {
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
    },
    "https://claude.ai/oauth/mcp-oauth-client-metadata": {
        "client_name": "Claude",
        "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
    },
}
OFFLINE_CLIENT_METADATA_START = (
    f"""
import json
from fastmcp.server.auth import cimd, ssrf
documents = {CLAUDE_CLIENTS!r}
async def fetch(url, **kwargs):
    document = documents[url] | {{"client_id": url, "token_endpoint_auth_method": "none"}}
    return ssrf.SSRFFetchResponse(json.dumps(document).encode(), 200, {{}})
cimd.ssrf_safe_fetch_response = fetch
"""
    + GITHUB_KEYS_FROM_ENVIRONMENT
    + START
)
SHARED_CLIENT_START = (
    """
from src.remote import RemoteAccess
build, shared = RemoteAccess.client, []
def client(self):
    if not shared:
        shared.append(build(self))
    return shared[0]
RemoteAccess.client = client
"""
    + START
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def clean_environment() -> dict[str, str]:
    """The test process's environment without any setting of this server."""
    return {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("OPENPROJECT_", "FASTMCP_"))
    } | {"PYTHONPATH": str(REPO), "PYTHONUTF8": "1"}


class RemoteServer:
    """One server process with its own fake identity provider and OpenProject."""

    def __init__(self, directory: Path, start: str = START) -> None:
        self._port = free_port()
        self._start = start
        self._directory = directory
        self.url = f"http://127.0.0.1:{self._port}"
        self.log_path = directory / "server.log"
        self.data_dir = directory / "data"
        self.idp = FakeIdentityProvider(f"{self.url}/auth/callback")
        self.openproject = FakeOpenProject(self.idp)
        self.github_api_key = secrets.token_hex(24)
        self.openproject.api_keys[self.github_api_key] = "github-bot"
        self.signing_key = secrets.token_hex(32)
        self.environment = {
            "OPENPROJECT_MCP_TRANSPORT": "http",
            "OPENPROJECT_MCP_ENABLE_WRITE": "true",
            "OPENPROJECT_URL": self.openproject.url.replace("127.0.0.1", "localhost"),
            "OPENPROJECT_MCP_PUBLIC_URL": self.url,
            "OPENPROJECT_MCP_HTTP_PORT": str(self._port),
            "OPENPROJECT_MCP_DATA_DIR": str(self.data_dir),
            "OPENPROJECT_MCP_OIDC_ISSUER": self.idp.issuer,
            "OPENPROJECT_MCP_OIDC_CLIENT_ID": MCP_CLIENT,
            "OPENPROJECT_MCP_OIDC_CLIENT_SECRET": self.idp.client_secret,
            "OPENPROJECT_MCP_OPENPROJECT_CLIENT_ID": OPENPROJECT_CLIENT,
            "OPENPROJECT_MCP_JWT_SIGNING_KEY": self.signing_key,
            "OPENPROJECT_MCP_GITHUB_OWNER_IDS": "1001",
            "OPENPROJECT_MCP_GITHUB_REPOSITORY_IDS": "2001,2002",
            "OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS": GITHUB_WORKFLOW,
            "OPENPROJECT_MCP_GITHUB_AUDIENCE": self.url,
            "OPENPROJECT_MCP_GITHUB_API_KEY": self.github_api_key,
            "TEST_GITHUB_JWKS_URI": f"{self.idp.url}/jwks",
            "LOG_LEVEL": "DEBUG",
            "FASTMCP_LOG_LEVEL": "DEBUG",
        }
        self._process: subprocess.Popen | None = None

    def start(self) -> None:
        with self.log_path.open("ab") as log:
            self._process = subprocess.Popen(
                [sys.executable, "-c", self._start],
                cwd=self._directory,
                env=clean_environment() | self.environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            assert self._process is not None
            if self._process.poll() is not None:
                break
            try:
                if httpx2.get(f"{self.url}/healthz").status_code == 200:
                    return
            except httpx2.TransportError:
                time.sleep(0.05)
        raise AssertionError(f"server did not start:\n{self.log()[-3000:]}")

    def stop(self) -> None:
        if self._process is not None:
            self._process.terminate()
            self._process.wait(timeout=20)

    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def post(self, token: str | None = None, **headers: str) -> httpx2.Response:
        sent = {"Accept": "application/json, text/event-stream"} | headers
        if token:
            sent["Authorization"] = f"Bearer {token}"
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        return httpx2.post(f"{self.url}/mcp", json=body, headers=sent, timeout=30)

    def client(self, login: "Login") -> Client:
        return Client(f"{self.url}/mcp", auth=login)


class Browser:
    """Follow redirects, approve the consent page and fill in the login form."""

    def __init__(self, server: RemoteServer, user: str) -> None:
        self._server = server
        self._user = user
        self.consent_page = ""

    async def open(self, url: str, until: str) -> str:
        """Return the first URL that starts with `until`, without opening it."""
        async with httpx2.AsyncClient() as http:
            response = await http.get(url)
            for _ in range(10):
                here = response.request.url
                if response.is_redirect:
                    there = str(here.join(response.headers["location"]))
                    if there.startswith(until):
                        return there
                    response = await http.get(there)
                elif "csrf_token" in response.text:
                    self.consent_page = response.text
                    fields = dict(
                        re.findall(
                            r'name="(txn_id|csrf_token)" value="([^"]+)"', response.text
                        )
                    )
                    response = await http.post(
                        here,
                        data=fields | {"action": "approve"},
                        headers={"Origin": self._server.url},
                    )
                elif "login" in response.text:
                    response = await http.post(here, data={"username": self._user})
                else:
                    break
        raise AssertionError(f"HTTP {response.status_code}: {response.text[:300]}")


class Login(OAuth):
    """The MCP client's OAuth, with a scripted browser."""

    def __init__(
        self, server: RemoteServer, user: str, previous: "Login | None" = None
    ) -> None:
        self.store = previous.store if previous else MemoryStore()
        super().__init__(
            f"{server.url}/mcp",
            client_name=f"client-of-{user}",
            token_storage=self.store,
            callback_port=previous.redirect_port if previous else None,
        )
        self.browser = Browser(server, user)
        self.logins = 0

    async def redirect_handler(self, authorization_url: str) -> None:
        self.logins += 1
        until = f"http://localhost:{self.redirect_port}"
        url = await self.browser.open(authorization_url, until)
        self.callback = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}

    async def callback_handler(self) -> AuthorizationCodeResult:
        return AuthorizationCodeResult(**self.callback)

    async def access_token(self) -> str:
        tokens = await self.token_storage_adapter.get_tokens()
        assert tokens is not None
        return str(tokens.access_token)


async def ask(
    client: Client, tool: str, arguments: dict | None = None, *, fails: bool = False
) -> str:
    result = await client.call_tool(tool, arguments or {}, raise_on_error=False)
    text = str(result.content[0].text)
    assert result.is_error is fails, text
    return text


async def whoami(client: Client) -> str:
    text = await ask(client, "check_permissions")
    found = re.search(r"\*\*Login\*\*: (\S+)", text)
    return found.group(1) if found else text
