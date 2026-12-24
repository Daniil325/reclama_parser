"""Handle one Chrome Native Messaging request per process."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sqlite3
import struct
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import SplitResult, urlsplit
from uuid import UUID, uuid4

from reclama_parser.application.observations import (
    ArchiveCaptureCommand,
    ScheduledReceipt,
)
from reclama_parser.config import PROJECT

_LOG = logging.getLogger("native_host")
HOST_NAME = "local.reclama_parser"
REGISTRY = (
    Path.home()
    / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
)
MAX_MESSAGE = 2 * 1024 * 1024


def extension_origin() -> str:
    """Return the allowed origin derived from the bundled manifest key."""
    manifest = json.loads(
        (PROJECT / "extension/manifest.json").read_text(encoding="utf-8")
    )
    digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    extension_id = digest.translate(
        str.maketrans("0123456789abcdef", "abcdefghijklmnop")
    )
    return f"chrome-extension://{extension_id}/"


def register() -> None:
    """Register this host with Chrome and print its location and origin."""
    path = REGISTRY / (HOST_NAME + ".json")
    config = {
        "name": HOST_NAME,
        "description": "Local ad archive",
        "path": str(PROJECT / "native_host.py"),
        "type": "stdio",
        "allowed_origins": [extension_origin()],
    }
    if (
        path.exists()
        and {
            **json.loads(path.read_text()),
            "description": config["description"],
        }
        != config
    ):
        raise SystemExit(f"Уже существует другая регистрация: {path}")
    REGISTRY.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with path.open("x", encoding="utf-8") as file:
            json.dump(config, file, indent=2)
    print(path)
    print(extension_origin())


def _capture_id(value: object) -> str:
    if value is None:
        return uuid4().hex
    if isinstance(value, str) and len(value) in (32, 36):
        try:
            return UUID(value).hex
        except ValueError as exc:
            raise ValueError("invalid_capture_id") from exc
    raise ValueError("invalid_capture_id")


def _page(value: object) -> SplitResult:
    if not isinstance(value, str):
        raise ValueError("invalid_page")
    page = urlsplit(value)
    if (
        page.scheme not in ("https", "http")
        or not page.hostname
        or page.username is not None
    ):
        raise ValueError("invalid_page")
    return page


def capture_command(message: object) -> ArchiveCaptureCommand:
    """Validate an extension request and build its application command."""
    if not isinstance(message, dict):
        raise ValueError("invalid_request")
    capture_id = _capture_id(message.get("capture_id"))
    page = _page(message.get("page"))
    source = message.get("source")
    cards = message.get("cards")
    if (
        source not in ("viewed", "scheduled")
        or not isinstance(cards, list)
        or len(cards) > 100
    ):
        raise ValueError("invalid_request")
    detected = message.get("detected")
    return ArchiveCaptureCommand(
        capture_id=capture_id,
        page=page._replace(path="/", query="", fragment="").geturl(),
        source=source,
        cards=cards,
        capture_screenshots=source == "scheduled"
        or message.get("capture") is True,
        detected=detected if type(detected) is int else None,
    )


def run_host(archive: Callable[[object], ScheduledReceipt]) -> None:
    """Handle a Chrome request or install the Native Messaging manifest."""
    os.umask(0o077)
    if sys.argv[1:] == ["--register"]:
        register()
        return
    if sys.argv[1:2] != [extension_origin()]:
        raise SystemExit("Use --register or launch from the Chrome extension.")
    try:
        (size,) = struct.unpack("=I", sys.stdin.buffer.read(4))
        if not 0 < size <= MAX_MESSAGE:
            raise ValueError("invalid_length")
        message = json.loads(sys.stdin.buffer.read(size))
    except (ValueError, struct.error) as exc:
        _LOG.info(
            "capture_request_rejected",
            extra={"event_fields": {"error_type": type(exc).__name__}},
        )
        reply = {"ok": False, "error": type(exc).__name__}
    else:
        try:
            reply = archive(message)
        except ValueError as exc:
            _LOG.info(
                "capture_request_rejected",
                extra={"event_fields": {"error_type": type(exc).__name__}},
            )
            reply = {"ok": False, "error": type(exc).__name__}
        except (OSError, sqlite3.Error) as exc:
            reply = {"ok": False, "error": type(exc).__name__}
    data = json.dumps(reply).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()
