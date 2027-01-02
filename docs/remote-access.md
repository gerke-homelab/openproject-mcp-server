# Remote access over HTTP

The server can run as an HTTP service that people reach from any MCP client. They log
in with OAuth at your identity provider, and every tool call reaches OpenProject as
that person. Nobody hands out an API key.

Stdio with an API key stays the default. Use HTTP mode only if you need remote clients.

## How it works

```
MCP client --OAuth--> this server --OpenID Connect--> identity provider
                          |
                          |  for each tool call: token exchange (RFC 8693)
                          v
                      OpenProject API, as the logged-in user
```

1. The MCP client gets a 401, finds the login, and registers itself.
2. The user approves the client on a consent page and logs in at the identity provider.
3. The client gets a token that only this server accepts.
4. For each tool call, the server exchanges the user's identity-provider token for a
   token whose audience is OpenProject, and calls the API with it.

OpenProject decides what the user may do, and records the user in its history.

## Requirements

- OpenProject that accepts JWTs from your OpenID Connect provider on API v3. This was
  checked against the source of OpenProject 17.7.
- An identity provider with refresh tokens and RFC 8693 token exchange that accepts an
  `audience`. The setup below is for Authentik, and follows the source of 2026.8.
  Other providers are not tested.
- A public hostname with TLS for this server. OpenProject can stay private.
- One persistent volume. Run exactly one replica: token refresh is locked per process.

## Setup

The examples use `mcp.example.com` for this server, `auth.example.com` for Authentik and
`openproject.example.com` for OpenProject.

### 1. Authentik: a provider for this server

Create an OAuth2/OpenID provider and an application for it:

| Setting | Value |
|---|---|
| Client type | Confidential |
| Redirect URI | `https://mcp.example.com/auth/callback` (strict) |
| Signing key | An RSA key (RS256) |
| Grant types | Authorization code, refresh token, token exchange |
| Scopes | `openid` and `offline_access` |
| Refresh token threshold | `days=15`, half of the refresh token's lifetime |

With the default threshold of zero, Authentik replaces its refresh token at every use. If
it then hangs for more than 30 seconds, the new token is lost and the user must log in
again. With a threshold, it replaces the token only when its end is near.

Bind the application to the users who may use this server.

### 2. Authentik: the provider that OpenProject uses

- Add a scope mapping with the scope name `api_v3`. The expression can return `{}`.
- Under **Federated OAuth2/OpenID Providers**, add the provider from step 1. Without
  this, the token exchange is refused.
- It must sign with an RSA key. Its application policies also apply to the exchange.

### 3. OpenProject

- Set the **JWKS URI** on the OpenID Connect provider. Without it, OpenProject refuses
  every JWT with "provider has no JWKS URI".
- Each user must log in to OpenProject through Authentik once. That links the account.

### 4. Run the image

```bash
docker build --tag openproject-mcp .
docker run --detach --name openproject-mcp \
  --env-file openproject-mcp.env \
  --restart unless-stopped --memory 768m \
  --log-opt max-size=10m --log-opt max-file=3 \
  --volume openproject-mcp-data:/data \
  --publish 127.0.0.1:8000:8000 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  openproject-mcp
```

`openproject-mcp.env`, readable only by its owner:

```bash
OPENPROJECT_URL=https://openproject.example.com
OPENPROJECT_MCP_PUBLIC_URL=https://mcp.example.com
OPENPROJECT_MCP_OIDC_ISSUER=https://auth.example.com/application/o/openproject-mcp/
OPENPROJECT_MCP_OIDC_CLIENT_ID=client-id-from-step-1
OPENPROJECT_MCP_OIDC_CLIENT_SECRET=client-secret-from-step-1
OPENPROJECT_MCP_OPENPROJECT_CLIENT_ID=client-id-that-openproject-uses
OPENPROJECT_MCP_JWT_SIGNING_KEY=output-of-openssl-rand-hex-32
```

Add `OPENPROJECT_MCP_ENABLE_WRITE=true` if people must also create and change data.
Without it, the server offers only tools that read.

The container runs as UID and GID 10001. A bind mount for `/data` must be writable by
that user.

The server reads the identity provider's metadata when it starts, and **exits if the
provider does not answer**. Use a restart policy, so that it starts when the provider is
back. An outage later does not stop it: see [Outages](#outages).

Without Docker, also set `OPENPROJECT_MCP_TRANSPORT=http` and
`OPENPROJECT_MCP_DATA_DIR`, then run `openproject-mcp`.

### 5. The reverse proxy

Give the server a hostname of its own, pass the original `Host` header, and forward
these paths:

- `/mcp`
- `/.well-known/oauth-protected-resource/mcp`
- `/.well-known/oauth-authorization-server`
- `/register`, `/authorize`, `/token`, `/consent`, `/auth/callback`

Do not put another login or a bot challenge in front of them: MCP clients cannot pass
it. Keep `/healthz` internal.

Do not buffer responses on `/mcp`. The server answers at once with an event stream and
sends a ping while a tool runs, so that no proxy or client gives up on a slow tool.

The server limits every request by itself:

| Limit | Value |
|---|---|
| Request body on `/mcp`, only read after a valid login | 16 MiB, about 12 MB of attachment. Each `,`, `[` and `{` counts as 32 bytes more, also inside a text |
| Request bodies on `/mcp` at the same time, without the first 32 KiB of each | 16 MiB for one user, 24 MiB for all users |
| Request body on `/register` and `/authorize` | 8 KiB |
| Request body on every other path | 64 KiB |
| Time to receive a body | 3 seconds, on `/mcp` 60 seconds |
| Unfinished bodies, not on `/mcp` | 50. One more ends the oldest |
| Query, and the OAuth `state` in it | 4 KiB and 2048 characters |
| Registrations, all callers together | 120 per minute |
| `/authorize`, `/consent` and `/auth/callback`, all callers together | 300 per minute |
| A registration without a completed login | Deleted after one hour. A completed login keeps it for 90 days |
| Connections | 200 |

These protections must be at the proxy, because the server cannot give them itself:

- **A rate limit for each client address** on `/register`, `/authorize`, `/consent` and
  `/auth/callback`, for example 30 per minute. Count an IPv6 `/64` as one address. Without
  it, one sender can use up the common limit and stop new logins. People who are logged in
  are not affected.
- **Buffered requests** on those paths and `/token`, so that the proxy waits for slow
  senders. Without it, many callers that stall can end a login whose body arrives slowly.
  The sizes must be in this order: limit of the server (64 KiB), body limit of the proxy,
  buffer of the proxy, for example 65 KiB and 66 KiB. A proxy such as Caddy sends on what
  it has when a body fills its buffer or goes over its limit. With these sizes, that part
  is over the limit of the server, which refuses it at once. With equal sizes, the server
  waits for the rest.
- **A looser limit on `/token` and `/mcp`.** The requests of hosted clients such as Claude
  come from a few shared addresses, so a strict limit stops real users. The server has no
  limit on `/token`, so that nobody can stop the refreshes of others. Without a limit at
  the proxy, a fast flood on `/token` can take all connections while it lasts.
- **Timeouts for idle connections and slow headers.** Do not publish the port of the
  server itself.

Callers without a login can cause log lines, so limit the size of the container's log, as
in step 4.

## Settings

| Variable | Required | Secret | Meaning |
|---|---|---|---|
| `OPENPROJECT_MCP_TRANSPORT` | yes | | `http`. The image sets it. Default: `stdio` |
| `OPENPROJECT_URL` | yes | | Base URL of OpenProject |
| `OPENPROJECT_MCP_PUBLIC_URL` | yes | | Public `https://` origin of this server, without a path |
| `OPENPROJECT_MCP_OIDC_ISSUER` | yes | | Issuer, exactly as the provider spells it, including the last slash |
| `OPENPROJECT_MCP_OIDC_CLIENT_ID` | yes | | Client ID of this server at the identity provider |
| `OPENPROJECT_MCP_OIDC_CLIENT_SECRET` | yes | yes | Its client secret |
| `OPENPROJECT_MCP_OPENPROJECT_CLIENT_ID` | yes | | Client ID that OpenProject uses at the identity provider |
| `OPENPROJECT_MCP_JWT_SIGNING_KEY` | yes | yes | At least 32 characters. Signs this server's tokens and encrypts its data. A new value logs everybody out |
| `OPENPROJECT_MCP_DATA_DIR` | yes | | Directory for the encrypted login state. The image sets `/data` |
| `OPENPROJECT_MCP_HTTP_HOST` | | | Listen address. Default: `127.0.0.1`. The image sets `0.0.0.0` |
| `OPENPROJECT_MCP_HTTP_PORT` | | | Default: `8000` |
| `OPENPROJECT_MCP_ALLOWED_HOSTS` | | | More `Host` values to accept, for example for a health check by another name |
| `OPENPROJECT_MCP_ALLOWED_REDIRECT_URIS` | | | Replaces the default list: the Claude callback, loopback, and the redirect pages of `vscode.dev` and `insiders.vscode.dev` |
| `OPENPROJECT_MCP_ENABLE_WRITE` | | | `true` offers the write tools to everybody who logs in. Default: `false`, a read-only server |
| `OPENPROJECT_MCP_EXCLUDE_TAGS` | | | HTTP default: `admin`. A value replaces the default, so include `admin` in it |

`OPENPROJECT_API_KEY` must not be set. The server names every missing or contradictory
setting and does not start.

`OPENPROJECT_PROXY` and `OPENPROJECT_CA_BUNDLE` apply to OpenProject only. The system
trust store must trust the identity provider.

## Clients

| Client | How it connects |
|---|---|
| Claude on the web, desktop and mobile | Add a custom connector with `https://mcp.example.com/mcp` |
| Claude Code on your machine | `claude mcp add --transport http openproject https://mcp.example.com/mcp`, then `/mcp` to log in |
| Claude Code in the cloud | Uses the connector of your Claude account |
| VS Code | Add an HTTP server with the same URL |
| GitHub Actions | GitHub's OIDC token, see below |
| GitHub Copilot cloud agent | Not possible: it supports no OAuth for MCP servers |

Another client needs its callback in `OPENPROJECT_MCP_ALLOWED_REDIRECT_URIS`, unless the
callback is on loopback. It must register itself at `/register`. A client ID that is the
URL of a metadata document works only for documents on `claude.ai`, `vscode.dev` and
`insiders.vscode.dev`: the server makes no request to any other host that a caller names.

If a tool says "Log in again", reconnect the server in the client.

## Outages

If the identity provider does not answer, the server cannot check or refresh a login. It
then answers `503` with `Retry-After` and the error `temporarily_unavailable`, not `401`.
Clients keep their login and continue when the provider is back. The server does not use
old signing keys for longer than an hour: every tool call needs the provider anyway, and
a withdrawn key must not stay valid.

One case can end a login: the provider replaces its refresh token, but its answer takes
more than 30 seconds. The refresh token threshold in [step 1](#1-authentik-a-provider-for-this-server)
makes that rare.

Use an access token lifetime of five minutes or more at the identity provider. The server
renews a token 30 seconds before its end, which also covers small clock differences.

## Security model

- **No HTTP without a login.** The server refuses to build an HTTP app that has none,
  also when another launcher asks for it.
- **Each user is separate.** Every tool call gets its own OpenProject client and its own
  exchanged token. Neither is cached or shared.
- **Tokens do not pass through.** The MCP client never sees a token of the identity
  provider or of OpenProject, and this server accepts only the tokens that it issued.
- **Consent on every login.** The page names the client and where the code goes. Only
  approve a login that you started.
- **State on disk is encrypted** with a key derived from the signing key.
- **Parallel sessions share a refresh.** Some clients run several sessions with one login.
  A refresh token that was just used gives the same answer again for 10 seconds. Later it
  is refused, and after a minute its use ends the login, because it may be stolen.
- **Logs contain no token, code or secret**, and control characters in them are escaped, so
  that a request cannot forge a line. The access log is off, because callback
  URLs carry authorization codes. Configure your reverse proxy not to log query strings.

What remains:

- A person who controls this server while it runs can act as every user who is logged
  in. Protect it like OpenProject.
- A user's MCP client can do all that the user can do through the active tools. With
  `OPENPROJECT_MCP_ENABLE_WRITE=true`, these include writes.
  Membership and delete tools do not carry the `admin` tag. To hide them, name them in
  `OPENPROJECT_MCP_EXCLUDE_TAGS`, for example `admin,memberships-write,delete_work_package`.
- A token that was already issued works until it expires, also after the user's access
  ends at the identity provider. Keep the access token lifetime short there. OpenProject
  still refuses a locked account.

## GitHub Actions

Jobs cannot log in. They can send the OIDC token that GitHub issues to them instead, and
then act as one OpenProject bot account. This is off unless you set all of these:

| Variable | Secret | Meaning |
|---|---|---|
| `OPENPROJECT_MCP_GITHUB_OWNER_IDS` | | Numeric IDs of the allowed owners |
| `OPENPROJECT_MCP_GITHUB_REPOSITORY_IDS` | | Numeric IDs of the allowed repositories |
| `OPENPROJECT_MCP_GITHUB_WORKFLOW_REFS` | | Allowed workflows, such as `owner/repo/.github/workflows/agent.yml@refs/heads/main`. No wildcards |
| `OPENPROJECT_MCP_GITHUB_AUDIENCE` | | The audience that the job asks for. Use the public URL |
| `OPENPROJECT_MCP_GITHUB_API_KEY` | yes | API key of the bot account |

Read the IDs with `gh api repos/OWNER/REPO --jq '.owner.id, .id'`. Names are refused,
because somebody else can take a name after it is renamed or deleted.

The job needs `permissions: id-token: write`. It requests a token with the audience from
above and sends it as `Authorization: Bearer`. The token lives for minutes only.

These callers see and call read tools only. Also give the bot account only the projects
that the jobs must read.

The token does not tell whether a pull request comes from a fork. The server therefore
refuses every `pull_request*` event and `workflow_run`, for all repositories.

What remains:

- Whoever can start an allowed workflow, or change it on its allowed branch or tag, reads
  what the bot reads. This includes events that outsiders cause, such as
  `issue_comment`. Protect the branch, and check the actor in the workflow.
- Every step in the job can request a token. A stolen token works until it expires.
- All jobs appear in OpenProject as the same bot account.
