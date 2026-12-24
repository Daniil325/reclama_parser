"""Wire the local review tools to SQLite and the archive."""

import logging
import os
from functools import partial
from pathlib import Path

from reclama_parser.application.materials import (
    CompareCreativesQueryHandler,
    ExportReviewCommandHandler,
    GetReviewContextQueryHandler,
    GetReviewGuidelinesQueryHandler,
    GetReviewMaterialQueryHandler,
)
from reclama_parser.application.reports import GetReportQueryHandler
from reclama_parser.application.reviews import (
    ClaimReviewCommandHandler,
    GetReviewQueryHandler,
    ListReviewsQueryHandler,
    RetryReviewCommandHandler,
    SaveReviewCommandHandler,
)
from reclama_parser.config import ARCHIVE, PROJECT
from reclama_parser.infrastructure.logging import configure_logging, log_event
from reclama_parser.infrastructure.materials import (
    archived,
    evidence_blocks,
    public_guidelines,
    rubric_and_references,
)
from reclama_parser.infrastructure.review_export import export_review
from reclama_parser.infrastructure.sqlite import SQLiteReviewStore
from reclama_parser.presentation.mcp import ReviewHandlers, create_server

_LOG = logging.getLogger(__name__)


def main() -> None:
    """Start the MCP stdio server with this checkout's archive."""
    os.umask(0o077)
    configure_logging()
    root = Path(os.environ.get("ADS_ARCHIVE", ARCHIVE)).resolve()
    references = Path(
        os.environ.get("ADS_REFERENCES", PROJECT / "references")
    ).resolve()
    store = SQLiteReviewStore(root)
    store.initialize()
    transaction = store.transaction
    read_evidence = partial(evidence_blocks, root)
    read_guidelines = partial(public_guidelines, references)
    server = create_server(
        ReviewHandlers(
            list_reviews=ListReviewsQueryHandler(transaction),
            get_review=GetReviewQueryHandler(transaction),
            claim_review=ClaimReviewCommandHandler(transaction),
            retry_review=RetryReviewCommandHandler(transaction),
            save_review=SaveReviewCommandHandler(transaction),
            get_report=GetReportQueryHandler(store.observations),
            get_material=GetReviewMaterialQueryHandler(
                transaction, partial(archived, root)
            ),
            get_guidelines=GetReviewGuidelinesQueryHandler(
                transaction, read_guidelines
            ),
            get_context=GetReviewContextQueryHandler(
                transaction,
                read_evidence,
                partial(rubric_and_references, references),
                read_guidelines,
            ),
            compare=CompareCreativesQueryHandler(transaction, read_evidence),
            export=ExportReviewCommandHandler(
                transaction, partial(export_review, root)
            ),
        )
    )
    log_event(_LOG, logging.INFO, "mcp_started")
    server.run(transport="stdio")
