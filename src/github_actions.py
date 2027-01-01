"""Let chosen GitHub Actions jobs call the server with GitHub's own OIDC token."""

import logging

from fastmcp.server.auth import AccessToken

from src.config import GitHubSettings
from src.login import ProviderTokenVerifier, unverified_claims

logger = logging.getLogger(__name__)

GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
GITHUB_JWKS_URI = f"{GITHUB_ISSUER}/.well-known/jwks"


def refusal(claims: dict, settings: GitHubSettings) -> str | None:
    """Return why a verified token may not be used, or None if it may.

    No claim says whether a pull request comes from a fork. Events that a fork can
    cause through a pull request are therefore refused for every repository.
    """
    event = claims.get("event_name")
    if not isinstance(event, str) or not event:
        return "no event name"
    if event.startswith("pull_request") or event == "workflow_run":
        return f"event {event}"
    if claims.get("repository_owner_id") not in settings.owner_ids:
        return "repository owner"
    if claims.get("repository_id") not in settings.repository_ids:
        return "repository"
    if claims.get("workflow_ref") not in settings.workflow_refs:
        return "workflow"
    return None


class GitHubActionsVerifier(ProviderTokenVerifier):
    """Accept a GitHub Actions OIDC token from an allowed workflow."""

    def __init__(self, settings: GitHubSettings) -> None:
        super().__init__(
            jwks_uri=GITHUB_JWKS_URI,
            issuer=GITHUB_ISSUER,
            audience=settings.audience,
            algorithm="RS256",
        )
        self._settings = settings

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return the token's claims, or None if the job is not allowed."""
        if unverified_claims(token).get("iss") != GITHUB_ISSUER:
            return None
        access = await super().verify_token(token)
        if access is None:
            return None
        reason = refusal(access.claims, self._settings)
        if reason is not None:
            logger.warning("Refused a GitHub Actions token: %s", reason)
            return None
        return access
