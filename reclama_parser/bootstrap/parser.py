"""Wire the browser collection CLI to Playwright and local text files."""

from functools import partial
from pathlib import Path

from reclama_parser.application.scans import (
    CollectAdsCommandHandler,
    SavePageCommandHandler,
)
from reclama_parser.infrastructure.browser import capture_ads, capture_markup
from reclama_parser.presentation.parser_cli import retry_debugging, run_parser


def main() -> None:
    """Run the one-off advertising collector."""
    write_text = partial(Path.write_text, encoding="utf-8")
    run_parser(
        SavePageCommandHandler(capture_markup, write_text),
        CollectAdsCommandHandler(
            partial(capture_ads, retry=retry_debugging), write_text
        ),
    )
