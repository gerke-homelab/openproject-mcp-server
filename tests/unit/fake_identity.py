"""A fake identity provider and a fake OpenProject on loopback ports.

The provider follows Authentik 2026.8: refresh tokens rotate, and a token exchange
needs the target provider to trust the caller. OpenProject follows 17.7: a JWT needs
the right issuer, audience, signature and scope, and a linked user.
"""

import base64
import hashlib
import json
import secrets
import sys
import threading
import time
from collections.abc import Callable
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
MCP_CLIENT = "mcp-client"
OPENPROJECT_CLIENT = "openproject-client"
LINKED_USERS = {"alice", "bob"}
CONNECTION = "X-Test-Connection"


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, owner: Any, port: int = 0) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.owner = owner
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        pass

    def _handle(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.headers[CONNECTION] = str(self.client_address[1])
        status, headers, body = self.server.owner.respond(  # type: ignore[attr-defined]
            self.command, self.path, self.headers, raw
        )
        payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PATCH = do_DELETE = _handle


def _json(body: dict, status: int = 200) -> tuple[int, dict, dict]:
    return status, {"Content-Type": "application/json"}, body


class FakeIdentityProvider:
    """Logs in whoever the login form names."""

    def __init__(self, callback: str, port: int = 0) -> None:
        self.callback = callback
        self.client_secret = secrets.token_hex(24)
        self.ttl = 3600
        self.refuse_exchange: str | None = None
        self.refuse_refresh: str | None = None
        self.omits_exchanged_scope = False
        self.is_down = False
        self.refresh_delay = 0.0
        self.refreshes_started = 0
        self.granted_api_scope = "api_v3"
        self.grants: list[tuple[str, str]] = []
        self.secrets: set[str] = {self.client_secret}
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._codes: dict[str, tuple[str, str, str]] = {}
        self._refresh: dict[str, tuple[str, str]] = {}
        self._issued: dict[str, tuple[str, str]] = {}
        self._server = _Server(self, port)
        self.url = self._server.url
        self.issuer = f"{self.url}/application/o/openproject-mcp/"
        self.openproject_issuer = f"{self.url}/application/o/openproject/"

    def count(self, grant: str, user: str) -> int:
        return self.grants.count((grant, user))

    def sign(self, claims: dict, key: Any = None) -> str:
        now = int(time.time())
        token = jwt.encode(
            {"iat": now, "exp": now + self.ttl, "jti": secrets.token_hex(8)} | claims,
            key or self._key,
            algorithm="RS256",
            headers={"kid": "provider"},
        )
        self.secrets.add(token)
        return token

    def decode(self, token: str, **checks: Any) -> dict:
        claims: dict = jwt.decode(
            token, self._key.public_key(), algorithms=["RS256"], **checks
        )
        return claims

    def end_all_sessions(self) -> None:
        self._refresh.clear()

    def _mint(self, client_id: str, user: str, scope: str) -> str:
        issuer = self.issuer if client_id == MCP_CLIENT else self.openproject_issuer
        token = self.sign(
            {"iss": issuer, "aud": client_id, "sub": f"uid-{user}", "scope": scope}
        )
        self._issued[token] = (client_id, user)
        return token

    def respond(self, method: str, target: str, headers: Any, raw: bytes) -> tuple:
        parts = urlsplit(target)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        path = parts.path
        if self.is_down:
            return 503, {"Content-Type": "text/html"}, b"<h1>down</h1>"
        if path.endswith("/.well-known/openid-configuration"):
            return _json(
                self._metadata(path.removesuffix(".well-known/openid-configuration"))
            )
        if path == "/jwks":
            key = json.loads(RSAAlgorithm.to_jwk(self._key.public_key()))
            return _json({"keys": [key | {"kid": "provider", "alg": "RS256"}]})
        if path == "/authorize":
            return self._authorize(method, query, form)
        if path == "/token":
            return self._token(headers, form)
        return _json({"error": "not_found"}, 404)

    def _metadata(self, path: str) -> dict:
        return {
            "issuer": f"{self.url}{path}",
            "authorization_endpoint": f"{self.url}/authorize",
            "token_endpoint": f"{self.url}/token",
            "jwks_uri": f"{self.url}/jwks",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": ["openid", "offline_access"],
        }

    def _authorize(self, method: str, query: dict, form: dict) -> tuple:
        if (
            query.get("client_id") != MCP_CLIENT
            or query.get("redirect_uri") != self.callback
            or query.get("code_challenge_method") != "S256"
        ):
            return _json({"error": "invalid_request"}, 400)
        if method == "GET":
            return 200, {"Content-Type": "text/html"}, b"<form>login</form>"
        code = secrets.token_urlsafe(24)
        self.secrets.add(code)
        self._codes[code] = (form["username"], query["code_challenge"], query["scope"])
        back = urlencode({"code": code, "state": query["state"]})
        return 302, {"Location": f"{self.callback}?{back}"}, b""

    def _token(self, headers: Any, form: dict) -> tuple:
        scheme, _, basic = headers.get("Authorization", "").partition(" ")
        if scheme == "Basic":
            name, _, secret = base64.b64decode(basic).decode().partition(":")
            form |= {"client_id": name, "client_secret": secret}
        if (form.get("client_id"), form.get("client_secret")) != (
            MCP_CLIENT,
            self.client_secret,
        ):
            return _json({"error": "invalid_client"}, 401)
        grant = form["grant_type"]
        if grant == EXCHANGE:
            return self._exchange(form)
        if grant == "authorization_code":
            user, challenge, scope = self._codes.pop(form["code"], ("", "", ""))
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            if base64.urlsafe_b64encode(digest).decode().rstrip("=") != challenge:
                return _json({"error": "invalid_grant"}, 400)
        else:
            user, scope = self._refresh.pop(form.get("refresh_token", ""), ("", ""))
            scope = form.get("scope", scope)
            self.refreshes_started += 1
            time.sleep(self.refresh_delay)
            if self.is_down:
                return 503, {"Content-Type": "text/html"}, b"<h1>down</h1>"
            if self.refuse_refresh:
                return _json({"error": self.refuse_refresh}, 400)
            if not user:
                return _json({"error": "invalid_grant"}, 400)
        self.grants.append((grant, user))
        body = {
            "access_token": self._mint(MCP_CLIENT, user, scope),
            "token_type": "Bearer",
            "expires_in": self.ttl,
            "scope": scope,
        }
        if "offline_access" in scope.split():
            body["refresh_token"] = secrets.token_urlsafe(24)
            self.secrets.add(body["refresh_token"])
            self._refresh[body["refresh_token"]] = (user, scope)
        return _json(body)

    def _exchange(self, form: dict) -> tuple:
        client_id, user = self._issued.get(form["subject_token"], ("", ""))
        if form.get("audience") != OPENPROJECT_CLIENT or "resource" in form:
            return _json({"error": "invalid_target"}, 400)
        if self.refuse_exchange:
            return _json({"error": self.refuse_exchange}, 400)
        if client_id != MCP_CLIENT or user == "denied":
            return _json({"error": "invalid_grant"}, 400)
        try:
            self.decode(form["subject_token"], options={"verify_aud": False})
        except jwt.PyJWTError:
            return _json({"error": "invalid_grant"}, 400)
        self.grants.append((EXCHANGE, user))
        scope = f"openid {self.granted_api_scope}".strip()
        body = {
            "access_token": self._mint(OPENPROJECT_CLIENT, user, scope),
            "token_type": "Bearer",
            "expires_in": self.ttl,
        }
        return _json(body if self.omits_exchanged_scope else body | {"scope": scope})


def _stored_file(headers: Any, raw: bytes) -> dict:
    head = f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode()
    for part in message_from_bytes(head + raw).walk():
        if name := part.get_filename():
            content = part.get_payload(decode=True)
            return {"id": 1, "fileName": name, "fileSize": len(content)}
    raise ValueError("The upload has no file")


class FakeOpenProject:
    """Answers every API path with the identity of the caller, and sets a cookie.

    ``resources`` gives other answers for a path, built from the caller's name.
    """

    def __init__(self, provider: FakeIdentityProvider, port: int = 0) -> None:
        self.provider = provider
        self.callers: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.api_keys: dict[str, str] = {}
        self.delay = 0.0
        self.resources: dict[str, Callable[[str], dict]] = {}
        self.callers_by_connection: dict[str, list[str]] = {}
        self.cookies: set[str] = set()
        self._server = _Server(self, port)
        self.url = self._server.url

    def _caller(self, authorization: str) -> str | None:
        scheme, _, credential = authorization.partition(" ")
        if scheme == "Basic":
            key = base64.b64decode(credential).decode().removeprefix("apikey:")
            return self.api_keys.get(key)
        try:
            claims = self.provider.decode(
                credential,
                audience=OPENPROJECT_CLIENT,
                issuer=self.provider.openproject_issuer,
            )
        except jwt.PyJWTError:
            return None
        user = claims["sub"].removeprefix("uid-")
        linked = user in LINKED_USERS and "api_v3" in claims["scope"].split()
        return user if linked else None

    def respond(self, method: str, target: str, headers: Any, raw: bytes) -> tuple:
        time.sleep(self.delay)
        self.requests.append((method, target))
        caller = self._caller(headers.get("Authorization", ""))
        self.callers.append(caller or "refused")
        if caller is None:
            return _json({"_type": "Error", "message": "Wrong credentials."}, 401)
        self.cookies.add(headers.get("Cookie", ""))
        connection = headers[CONNECTION]
        self.callers_by_connection.setdefault(connection, []).append(caller)
        path = urlsplit(target).path.removeprefix("/api/v3")
        user = {
            "_type": "User",
            "id": 1,
            "name": caller,
            "login": caller,
            "status": "active",
        }
        root = {
            "_type": "Root",
            "instanceName": "OpenProject",
            "coreVersion": "17.7.2",
            "_links": {"user": {"href": "/api/v3/users/1", "title": caller}},
        }
        default = user if path.strip("/") else root
        answer = self.resources[path](caller) if path in self.resources else default
        if method == "POST" and path.endswith("/attachments"):
            answer = _stored_file(headers, raw)
        cookie = {"Set-Cookie": f"login={caller}; Path=/"}
        return 200, {"Content-Type": "application/json"} | cookie, answer


if __name__ == "__main__":
    FakeIdentityProvider("http://127.0.0.1/auth/callback", int(sys.argv[1]))
    threading.Event().wait()
