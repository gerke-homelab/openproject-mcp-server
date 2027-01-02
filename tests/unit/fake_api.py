"""An in-memory OpenProject API for unit tests of write paths."""

from copy import deepcopy
from typing import Any

from src.client import OpenProjectClient, OpenProjectError

REFUSAL = "API Error 422: the server refused this"


class FakeApi:
    """Answers requests like the server: a write returns the stored resource."""

    def __init__(self, **resources: dict[str, Any]):
        self.resources = {
            f"/{path.replace('__', '/')}": resource
            for path, resource in resources.items()
        }
        self.refused_method: str | None = None
        self.writes: list[tuple[str, str, dict | None]] = []
        self.client = OpenProjectClient("https://op.test", "secret-key")
        self.client._request = self._request  # type: ignore[method-assign]

    async def _request(
        self, method: str, endpoint: str, data: dict | None = None
    ) -> dict:
        if method != "GET":
            self.writes.append((method, endpoint, deepcopy(data)))
        if method == self.refused_method:
            raise OpenProjectError(REFUSAL)
        if method == "DELETE":
            return {}
        if method == "POST":
            return {"id": 900, **(data or {})}
        if endpoint not in self.resources:
            raise OpenProjectError(f"API Error 404: {endpoint}")
        stored = deepcopy(self.resources[endpoint])
        if method == "GET":
            return stored
        sent = data or {}
        links = {**stored.get("_links", {}), **sent.get("_links", {})}
        return {**stored, **sent, "_links": links}
