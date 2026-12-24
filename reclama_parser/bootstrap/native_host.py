"""Wire Chrome Native Messaging to the local observation archive."""

import logging
import sqlite3
from functools import partial
from uuid import UUID

from reclama_parser.application.observations import (
    ArchiveCaptureCommandHandler,
    ScheduledReceipt,
    prepare_capture,
)
from reclama_parser.config import ARCHIVE
from reclama_parser.infrastructure.archive_files import (
    publish_capture,
    write_atomic,
)
from reclama_parser.infrastructure.capture_media import (
    download_image,
    save_image,
    save_screenshot,
)
from reclama_parser.infrastructure.logging import configure_logging, log_event
from reclama_parser.infrastructure.sqlite import SQLiteCaptureRepository
from reclama_parser.presentation.native_messaging import (
    capture_command,
    run_host,
)

_LOG = logging.getLogger(__name__)


def archive(message: object) -> ScheduledReceipt:
    """Archive one capture from the extension and return its receipt."""
    command = capture_command(message)
    handler = ArchiveCaptureCommandHandler(
        repository=SQLiteCaptureRepository(ARCHIVE),
        prepare=partial(
            prepare_capture,
            save_image=partial(save_image, ARCHIVE, fetch=download_image),
            save_screenshot=partial(save_screenshot, ARCHIVE),
        ),
        stage_file=lambda file, data: write_atomic(
            (ARCHIVE / file).with_suffix(".pending"), data
        ),
        publish_file=lambda file: publish_capture(ARCHIVE / file),
        report_publish_failure=_log_publish_failure,
    )
    capture_id = str(UUID(command.capture_id))
    try:
        receipt = handler(command)
    except (OSError, sqlite3.Error) as exc:
        log_event(
            _LOG,
            logging.ERROR,
            "capture_archive_failed",
            capture_id=capture_id,
            source=command.source,
            error_type=type(exc).__name__,
        )
        raise
    log_event(
        _LOG,
        logging.INFO,
        "capture_archived",
        capture_id=capture_id,
        source=command.source,
        cards=receipt["count"],
        images=receipt["images"],
        screenshots=receipt["screenshots"],
    )
    return receipt


def _log_publish_failure(capture_id: str, exc: OSError) -> None:
    log_event(
        _LOG,
        logging.ERROR,
        "snapshot_publication_failed",
        capture_id=str(UUID(capture_id)),
        error_type=type(exc).__name__,
        errno=exc.errno,
    )


def main() -> None:
    """Start the one-message Chrome host on stdin and stdout."""
    configure_logging()
    run_host(archive)
