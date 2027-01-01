"""OAuth clients whose ID is the URL of a document that describes them.

A caller without a login chooses that URL, and the server reads it. So only documents
on known hosts count, and reading them cannot use up what other requests need.
"""

import asyncio
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from urllib.parse import urlsplit

from fastmcp.server.auth import TokenVerificationError
from fastmcp.server.auth.oauth_proxy.models import ProxyDCRClient

KNOWN_ORIGINS = (
    "https://claude.ai/",
    "https://vscode.dev/",
    "https://insiders.vscode.dev/",
)
KNOWN_DOCUMENTS = frozenset(
    {
        "https://claude.ai/oauth/claude-code-client-metadata",
        "https://claude.ai/oauth/mcp-oauth-client-metadata",
        "https://vscode.dev/oauth/client-metadata.json",
        "https://insiders.vscode.dev/oauth/client-metadata.json",
    }
)
OTHER_DOCUMENTS = 12
READERS = 4
WAIT_SECONDS = 25.0


def names_a_host(client_id: str) -> bool:
    """Tell whether a client ID is a URL, and not one that the server gave out."""
    try:
        return bool(urlsplit(client_id).netloc)
    except ValueError:
        return True


class _LastGood:
    """The last good version of each document, in a fixed number of places.

    Each of KNOWN_DOCUMENTS has its own place. All other URLs share the rest, because a
    caller can invent them: some hosts copy the spelling of the URL into the document.
    """

    def __init__(self) -> None:
        self._known: dict[str, ProxyDCRClient] = {}
        self._others: dict[str, ProxyDCRClient] = {}

    def get(self, url: str) -> ProxyDCRClient | None:
        return self._known.get(url) or self._others.get(url)

    def keep(self, url: str, client: ProxyDCRClient) -> None:
        if url in KNOWN_DOCUMENTS:
            self._known[url] = client
            return
        self._others.pop(url, None)
        self._others[url] = client
        if len(self._others) > OTHER_DOCUMENTS:
            del self._others[next(iter(self._others))]


def _describes(client: ProxyDCRClient, url: str) -> bool:
    """Tell whether the ID in the document is exactly the URL that was read."""
    document = client.cimd_document
    return document is not None and str(document.client_id) == url


class ClientDocuments:
    """Reads the documents in a few threads that no other work shares.

    A name that does not resolve holds its thread until the operating system gives up,
    also after the caller has left.
    """

    def __init__(self, read: Callable[[str], Awaitable[ProxyDCRClient | None]]) -> None:
        self._read = read
        self._threads = ThreadPoolExecutor(READERS, "client-document")
        self._free = threading.BoundedSemaphore(READERS)
        self._last_good = _LastGood()

    def _start(self, url: str) -> Future[ProxyDCRClient | None]:
        if not self._free.acquire(blocking=False):
            raise TimeoutError

        async def read() -> ProxyDCRClient | None:
            return await self._read(url)

        reading = self._threads.submit(lambda: asyncio.run(read()))
        reading.add_done_callback(lambda _: self._free.release())
        return reading

    async def client(self, url: str) -> ProxyDCRClient | None:
        """Return the client that a document describes, or None if there is none.

        While a document cannot be read, its last good version counts.

        Raises:
            TokenVerificationError: the document was never read and cannot be now.
        """
        if not url.startswith(KNOWN_ORIGINS):
            return None
        last_good = self._last_good.get(url)
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                client = await asyncio.wrap_future(self._start(url))
        except TimeoutError:
            if last_good is None:
                raise TokenVerificationError(
                    "The client's metadata document cannot be read. Try again later"
                ) from None
            return last_good
        if client is None or not _describes(client, url):
            return last_good
        self._last_good.keep(url, client)
        return client
