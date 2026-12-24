"""Wire manual observation import to the local file and SQLite adapters."""

import logging
import os
from functools import partial
from pathlib import Path

from reclama_parser.application.observations import (
    ImportObservationCommand,
    ImportObservationCommandHandler,
)
from reclama_parser.config import ARCHIVE
from reclama_parser.infrastructure.archive_files import store_local_image
from reclama_parser.infrastructure.logging import configure_logging, log_event
from reclama_parser.infrastructure.sqlite import enqueue
from reclama_parser.presentation.import_cli import run_import

_LOG = logging.getLogger(__name__)


def import_observation(root: Path, command: ImportObservationCommand) -> str:
    """Import one observation into the requested local archive."""
    handler = ImportObservationCommandHandler(
        store_image=partial(store_local_image, root),
        record=partial(enqueue, root),
    )
    review_id = handler(command)
    log_event(_LOG, logging.INFO, "observation_imported", review_id=review_id)
    return review_id


def main() -> None:
    """Import a card through the command-line interface."""
    configure_logging()
    root = Path(os.environ.get("ADS_ARCHIVE", ARCHIVE))
    run_import(partial(import_observation, root))
