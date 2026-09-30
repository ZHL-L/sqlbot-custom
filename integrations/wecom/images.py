"""Fetch SQLBot charts and upload temporary WeCom image media."""
import asyncio
import base64
import hashlib
import re
import uuid
from urllib.parse import urlsplit, urlunsplit

import httpx

MAX_IMAGE_BYTES = 10 * 1024 * 1024
CHUNK_BYTES = 512 * 1024


async def checked_reply(client, frame, body, cmd=None):
    async with asyncio.timeout(8):
        ack = await client.reply(frame, body, cmd=cmd)
    if not isinstance(ack, dict):
        raise ValueError("missing_media_ack")
    if ack.get("errcode", 0) != 0:
        raise RuntimeError(f"errcode={int(ack['errcode'])}")
    return ack


async def upload_image(client, item):
    """Use the official init/chunk/finish protocol; never log media or IDs.

    Wire format follows WecomTeam/aibot-node-sdk src/client.ts uploadMedia.
    Each upload operation has its own request ID, separate from the chat reply.
    """
    raw = base64.b64decode(item["image"]["base64"], validate=True)
    validated = image_item(raw)

    async def send(stage, body):
        cmd = "aibot_upload_media_" + stage
        frame = {"headers": {"req_id": cmd + "_" + uuid.uuid4().hex}}
        return await checked_reply(client, frame, body, cmd)

    async with asyncio.timeout(45):
        ack = await send("init", {
            "type": "image", "filename": "chart.png" if raw.startswith(b"\x89PNG") else "chart.jpg",
            "total_size": len(raw), "total_chunks": (len(raw) + CHUNK_BYTES - 1) // CHUNK_BYTES,
            "md5": validated["image"]["md5"],
        })
        upload_id = (ack.get("body") or {}).get("upload_id")
        if not isinstance(upload_id, str) or not upload_id:
            raise ValueError("missing_upload_id")
        for index, offset in enumerate(range(0, len(raw), CHUNK_BYTES)):
            await send("chunk", {"upload_id": upload_id, "chunk_index": index,
                "base64_data": base64.b64encode(raw[offset:offset + CHUNK_BYTES]).decode("ascii")})
        ack = await send("finish", {"upload_id": upload_id})
        media_id = (ack.get("body") or {}).get("media_id")
        if not isinstance(media_id, str) or not media_id:
            raise ValueError("missing_media_id")
        return media_id


def image_item(raw):
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("chart_too_large")
    if not (raw.startswith(b"\x89PNG\r\n\x1a\n") or raw.startswith(b"\xff\xd8\xff")):
        raise ValueError("invalid_chart_image")
    return {"msgtype": "image", "image": {
        "base64": base64.b64encode(raw).decode("ascii"),
        # Required by the WeCom wire protocol; not used for authentication.
        "md5": hashlib.md5(raw, usedforsecurity=False).hexdigest(),
    }}


def image_endpoint(image_url, mcp_url):
    image, mcp = urlsplit(image_url), urlsplit(mcp_url)

    def origin(url):
        host = url.hostname
        if host in ("localhost", "127.0.0.1", "::1"):
            host = "loopback"
        return url.scheme, host, url.port or (443 if url.scheme == "https" else 80)

    # Only download SQLBot's generated chart files from the configured service.
    # Use its configured hostname, including when SERVER_IMAGE_HOST uses localhost.
    if (image.scheme not in ("http", "https") or image.username or image.password
            or image.query or image.fragment or origin(image) != origin(mcp)
            or not re.fullmatch(r"/images/c_\d+_r_\d+\.png", image.path)):
        raise ValueError("untrusted_chart_url")
    return urlunsplit((mcp.scheme, mcp.netloc, image.path, "", ""))


async def fetch_image_item(image_url, mcp_url, *, transport=None):
    endpoint = image_endpoint(image_url, mcp_url)
    async with asyncio.timeout(12):
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False,
                                     transport=transport) as client:
            async with client.stream("GET", endpoint) as response:
                response.raise_for_status()
                if int(response.headers.get("content-length", "0")) > MAX_IMAGE_BYTES:
                    raise ValueError("chart_too_large")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise ValueError("chart_too_large")
    return image_item(bytes(data))
