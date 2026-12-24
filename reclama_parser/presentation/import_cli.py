"""Import a cropped screenshot from the local filesystem."""

import argparse
import os
from collections.abc import Callable
from pathlib import Path

from reclama_parser.application.observations import ImportObservationCommand


def run_import(
    import_observation: Callable[[ImportObservationCommand], str],
) -> None:
    """Parse the CLI request and import a single card."""
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="Добавить в очередь MCP снимок одной рекламной карточки."
    )
    parser.add_argument("--site", required=True)
    parser.add_argument("--advertiser", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--screenshot", type=Path, required=True)
    parser.add_argument("--original", type=Path)
    args = parser.parse_args()
    command = ImportObservationCommand(
        site=args.site,
        advertiser=args.advertiser,
        title=args.title,
        screenshot=args.screenshot,
        original=args.original,
    )
    try:
        print(import_observation(command))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
