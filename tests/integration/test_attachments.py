"""Integration tests: attachments."""

import base64
import re
from unittest.mock import patch

import aiohttp
import pytest

from src.client import OpenProjectAPIError, OpenProjectClient
from src.tools.attachments import (
    UploadAttachmentInput,
    delete_attachment,
    get_attachment,
    list_attachments,
    upload_attachment,
)

pytestmark = pytest.mark.integration


async def _download(client: OpenProjectClient, attachment_id: int) -> bytes:
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=client.ssl_context)
    ) as session:
        url = f"{client.base_url}/api/v3/attachments/{attachment_id}/content"
        async with session.get(url, headers=client.headers) as response:
            response.raise_for_status()
            return await response.read()


async def test_an_uploaded_file_comes_back_unchanged(
    client: OpenProjectClient, fresh_wp: int
) -> None:
    content = bytes(range(256)) * 4
    with patch("src.tools.attachments.get_client", return_value=client):
        uploaded = await upload_attachment(
            UploadAttachmentInput(
                container_type="work_packages",
                container_id=fresh_wp,
                file_content_base64=base64.encodebytes(content).decode(),
                filename="every-byte.bin",
            )
        )
        found = re.search(r"\*\*ID\*\*: (\d+)", uploaded)
        assert found, uploaded
        attachment_id = int(found[1])
        try:
            listed = await list_attachments("work_packages", fresh_wp)
            assert f"**every-byte.bin** (ID: {attachment_id}, 1,024 bytes)" in listed
            assert "every-byte.bin" in await get_attachment(attachment_id)
            assert await _download(client, attachment_id) == content
        finally:
            deleted = await delete_attachment(attachment_id)
        assert deleted.startswith("✅"), deleted
    with pytest.raises(OpenProjectAPIError, match="404"):
        await client.get_attachment(attachment_id)
