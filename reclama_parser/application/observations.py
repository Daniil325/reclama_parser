"""Archive a capture and publish its committed JSON snapshot."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, TypedDict
from urllib.parse import urlsplit
from uuid import uuid4

_SCREENSHOT_ERRORS = (
    "card_not_fully_visible",
    "chrome_capture_failed",
    "frame_unavailable",
    "card_changed",
    "capture_budget",
)
_CARD_FIELDS = (
    "slot",
    "ad_id",
    "title",
    "advertiser",
    "image_url",
    "click_url",
)


class Snapshot(TypedDict):
    """Observation data ready for insertion in the archive."""

    page: str
    source: str
    captured_at: str
    cards: list[dict[str, object]]


class DetectedSnapshot(Snapshot, total=False):
    """A snapshot which may include the scheduled discovery count."""

    detected: int


class CaptureReceipt(TypedDict):
    """The persisted result for one Chrome capture."""

    ok: bool
    count: int
    images: int
    screenshots: int
    file: str
    screenshot_errors: list[str]


class ScheduledReceipt(CaptureReceipt, total=False):
    """The optional discovery count from a scheduled capture."""

    detected: int


StageCapture = Callable[[DetectedSnapshot], ScheduledReceipt]


class CaptureRepository(Protocol):
    """The SQLite boundary for capture receipts and observation counts."""

    def get(self, capture_id: str) -> ScheduledReceipt | None:
        """Load the original receipt if this logical capture already exists."""

    def record(
        self, capture_id: str, snapshot: DetectedSnapshot, stage: StageCapture
    ) -> ScheduledReceipt:
        """Persist the receipt and advance counts once per capture ID."""

    def pending(self) -> list[tuple[str, ScheduledReceipt]]:
        """Load committed snapshots awaiting publication."""

    def mark_published(self, capture_id: str) -> None:
        """Record successful publication."""


@dataclass(frozen=True)
class ArchiveCaptureCommand:
    """One validated capture request from the browser."""

    capture_id: str
    page: str
    source: str
    cards: list[object]
    capture_screenshots: bool
    detected: int | None


@dataclass(frozen=True)
class ArchiveCaptureCommandHandler:
    """Stage an export, commit the observation, then publish the export."""

    repository: CaptureRepository
    prepare: Callable[[ArchiveCaptureCommand], DetectedSnapshot]
    stage_file: Callable[[str, bytes], None]
    publish_file: Callable[[str], None]
    report_publish_failure: Callable[[str, OSError], None]

    def __call__(self, command: ArchiveCaptureCommand) -> ScheduledReceipt:
        receipt = self.repository.get(command.capture_id)
        if receipt is None:
            snapshot = self.prepare(command)
            receipt = self.repository.record(
                command.capture_id, snapshot, self._stage
            )
        self._publish_pending()
        return receipt

    def _stage(self, snapshot: DetectedSnapshot) -> ScheduledReceipt:
        captured = datetime.fromisoformat(snapshot["captured_at"])
        source = snapshot["source"]
        filename = f"{captured:%Y-%m-%d/%H%M%S}-{source}-{uuid4().hex}.json"
        data = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
        self.stage_file(filename, data.encode())
        records = snapshot["cards"]
        errors = {
            error
            for record in records
            if isinstance(error := record.get("screenshot_error"), str)
        }
        receipt: ScheduledReceipt = {
            "ok": True,
            "count": len(records),
            "images": sum(bool(r["image_path"]) for r in records),
            "screenshots": sum(bool(r.get("screenshot_path")) for r in records),
            "file": filename,
            "screenshot_errors": sorted(errors),
        }
        if "detected" in snapshot:
            receipt["detected"] = snapshot["detected"]
        return receipt

    def _publish_pending(self) -> None:
        for capture_id, receipt in self.repository.pending():
            try:
                self.publish_file(receipt["file"])
            except OSError as exc:
                self.report_publish_failure(capture_id, exc)
            else:
                self.repository.mark_published(capture_id)


def prepare_capture(
    command: ArchiveCaptureCommand,
    *,
    save_image: Callable[[str], dict[str, str | None]],
    save_screenshot: Callable[[object], dict[str, str]],
) -> DetectedSnapshot:
    """Prepare matched card data and collect its available media."""
    records: list[dict[str, object]] = []
    for card in command.cards:
        if not isinstance(card, dict):
            raise ValueError("invalid_card")
        record = {key: card.get(key) for key in _CARD_FIELDS}
        if not all(v is None or isinstance(v, str) for v in record.values()):
            raise ValueError("invalid_card")
        if card.get("match") in (
            "advertiser",
            "advertiser_domain",
            "click_domain",
        ):
            record["match"] = card["match"]
        else:
            continue
        layout = card.get("layout", {})
        if not isinstance(layout, dict):
            raise ValueError("invalid_card_layout")
        record["layout"] = {
            k: layout[k]
            for k in (
                "card_width",
                "card_height",
                "image_width",
                "image_height",
                "natural_width",
                "natural_height",
                "viewport_width",
                "viewport_height",
                "pixel_ratio",
            )
            if isinstance(layout.get(k), (int, float))
            and 0 <= layout[k] <= 100000
        }
        if command.capture_screenshots and "screenshot" in card:
            record.update(save_screenshot(card["screenshot"]))
        elif (
            command.capture_screenshots
            and card.get("screenshot_error") in _SCREENSHOT_ERRORS
        ):
            record["screenshot_error"] = card["screenshot_error"]
        records.append(record)
    captured_at = datetime.now(timezone.utc).isoformat()
    clicks = {r["click_url"] for r in records if r["click_url"]}
    urls: dict[str, None] = {}
    for record in records:
        url = record["image_url"]
        if isinstance(url, str) and url and url not in clicks:
            urls[url] = None
    with ThreadPoolExecutor(max_workers=5) as pool:
        images = dict(zip(urls, pool.map(save_image, urls)))
    for record in records:
        url = record["image_url"]
        saved = images.get(url) if isinstance(url, str) else None
        record.update(saved or {"image_path": None})

    snapshot: DetectedSnapshot = {
        "captured_at": captured_at,
        "source": command.source,
        "page": command.page,
        "cards": records,
    }
    detected = command.detected
    if (
        command.source == "scheduled"
        and detected is not None
        and len(records) <= detected <= 300000
    ):
        snapshot["detected"] = detected
    return snapshot


@dataclass(frozen=True)
class ImportObservationCommand:
    """A cropped screenshot and optional original supplied by a reviewer."""

    site: str
    advertiser: str
    title: str
    screenshot: Path
    original: Path | None = None


@dataclass(frozen=True)
class ImportObservationCommandHandler:
    """Archive manually supplied materials and return the new review ID."""

    store_image: Callable[[str, Path], tuple[str, str]]
    record: Callable[[Snapshot], list[str]]

    def __call__(self, command: ImportObservationCommand) -> str:
        url = urlsplit(command.site)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
        ):
            raise ValueError(
                "Укажите HTTP(S)-адрес площадки без данных авторизации."
            )
        if not command.title.strip() or not command.advertiser.strip():
            raise ValueError("Нужны заголовок и рекламодатель.")
        screenshot, screenshot_digest = self.store_image(
            "screenshots", command.screenshot
        )
        card: dict[str, object] = {
            "match": "manual",
            "title": command.title,
            "advertiser": command.advertiser,
            "layout": {},
            "slot": "manual",
            "screenshot_path": screenshot,
            "screenshot_sha256": screenshot_digest,
        }
        if command.original is not None:
            card["image_path"], card["sha256"] = self.store_image(
                "images", command.original
            )
        [review_id] = self.record(
            {
                "page": url._replace(path="/", query="", fragment="").geturl(),
                "source": "manual",
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "cards": [card],
            }
        )
        return review_id
