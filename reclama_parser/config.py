"""Paths shared by the entry points in a source checkout."""

from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ARCHIVE = PROJECT / "archive"
