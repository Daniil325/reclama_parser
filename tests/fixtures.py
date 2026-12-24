"""Synthetic images and a reference catalog for review tests."""

import json
import struct
import zlib
from pathlib import Path

from reclama_parser.application.observations import ImportObservationCommand
from reclama_parser.bootstrap.importer import import_observation

ADVERTISER = "advertiser.example"
CAMPAIGN = "Пример кампании"


def _png(red: int, green: int, blue: int) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes((0, red, green, blue))))
        + chunk(b"IEND", b"")
    )


PNG = _png(43, 82, 156)
SCREENSHOT_PNG = _png(182, 149, 43)


def write_reference_examples(root: Path) -> tuple[Path, Path]:
    """Create distinct positive and negative image fixtures and their rubric."""
    folder = root / "example-advertiser" / "example-campaign"
    good = folder / "good" / "visible_logo.png"
    bad = folder / "bad" / "covered_logo.png"
    good.parent.mkdir(parents=True)
    bad.parent.mkdir()
    good.write_bytes(_png(55, 129, 83))
    bad.write_bytes(_png(164, 47, 42))
    rubric = {
        "advertiser_domain": ADVERTISER,
        "project": CAMPAIGN,
        "rubric_version": "logo_visibility_v1",
        "criterion": "Проверь видимость логотипа на размещении.",
        "examples": [
            {
                "file": good.relative_to(folder).as_posix(),
                "verdict": "ok",
                "reason": "Логотип виден целиком.",
            },
            {
                "file": bad.relative_to(folder).as_posix(),
                "verdict": "revise",
                "reason": "Плашка перекрывает логотип.",
            },
        ],
    }
    (folder / "guidelines.json").write_text(
        json.dumps(rubric, ensure_ascii=False), encoding="utf-8"
    )
    return good, bad


def import_card(
    root: Path,
    site: str,
    advertiser: str,
    title: str,
    screenshot: Path,
    original: Path | None = None,
) -> str:
    """Seed one review through the manual import workflow."""
    return import_observation(
        root,
        ImportObservationCommand(site, advertiser, title, screenshot, original),
    )
