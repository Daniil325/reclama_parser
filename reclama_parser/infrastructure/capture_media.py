"""Acquire originals over HTTPS and store extension screenshots."""

from __future__ import annotations

import base64
import http.client
import ipaddress
import socket
import ssl
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from reclama_parser.infrastructure.archive_files import (
    MAX_IMAGE,
    image_type,
    store_image,
)

MAX_SCREENSHOT_ENCODED = 240 * 1024


class ImageConnection(http.client.HTTPSConnection):
    """Connect to a validated public IP and verify TLS for the DNS name."""

    def connect(self) -> None:
        for family, kind, proto, _, address in socket.getaddrinfo(
            self.host, 443, type=socket.SOCK_STREAM
        ):
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                continue
            with socket.socket(family, kind, proto) as sock:
                sock.settimeout(self.timeout)
                try:
                    sock.connect(address)
                except OSError:
                    continue
                self.sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=self.host
                )
                return
        raise OSError("no_public_route")


def download_image(url: str) -> bytes:
    """Read one bounded image from HTTPS using the validated connection."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.port not in (443, None)
        or parsed.username is not None
        or not parsed.path.startswith("/")
        or parsed.path.startswith("//")
        or "\\" in parsed.netloc
    ):
        raise ValueError("unsupported_origin")
    connection = ImageConnection(parsed.hostname, timeout=5)
    try:
        connection.request(
            "GET", parsed.path + ("?" + parsed.query if parsed.query else "")
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"http_{response.status}")
        data = response.read(MAX_IMAGE + 1)
    finally:
        connection.close()
    if not data or len(data) > MAX_IMAGE:
        raise ValueError("invalid_size")
    return data


def save_image(
    root: Path, url: str, *, fetch: Callable[[str], bytes]
) -> dict[str, str | None]:
    """Download an original and return its archive metadata or error code."""
    try:
        relative, digest = store_image(root, "images", fetch(url))
        return {"image_path": relative, "sha256": digest}
    except (ValueError, OSError, http.client.HTTPException) as exc:
        return {
            "image_path": None,
            "image_error": str(exc)[:100]
            if type(exc) is ValueError
            else type(exc).__name__,
        }


def save_screenshot(root: Path, encoded: object) -> dict[str, str]:
    """Store a bounded JPEG supplied by the extension."""
    try:
        if (
            not isinstance(encoded, str)
            or not 0 < len(encoded) <= MAX_SCREENSHOT_ENCODED
        ):
            raise ValueError("invalid_screenshot_size")
        raw = base64.b64decode(encoded, validate=True)
        if image_type(raw) != "jpg":
            raise ValueError("unsupported_screenshot")
        path, digest = store_image(root, "screenshots", raw)
        return {"screenshot_path": path, "screenshot_sha256": digest}
    except (ValueError, OSError):
        return {"screenshot_error": "invalid_or_unwritable_screenshot"}
