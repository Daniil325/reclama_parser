"""Use cases and persistence contracts for the local review queue."""

from __future__ import annotations

import secrets
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol

from reclama_parser.domain.reviews import (
    Review,
    ReviewFilter,
    ReviewIssue,
    ReviewReport,
    Verdict,
)


class ReviewRepository(Protocol):
    """Data access within one review transaction."""

    def get(self, review_id: str) -> Review:
        """Load a review, raising ReviewError for an unknown ID."""

    def list(
        self, state: ReviewFilter, now: int, limit: int, offset: int
    ) -> tuple[int, list[Review]]:
        """Load a page and its total in the same read transaction."""

    def history(self, review_id: str) -> list[dict[str, object]]:
        """Load previous attempts in order."""

    def find_available(
        self, now: int, review_id: str | None, require_screenshot: bool
    ) -> Review | None:
        """Find the oldest candidate for a claim."""

    def set_claim(self, review_id: str, token: str, expires_at: int) -> None:
        """Store a lease for the selected review."""

    def save(self, review_id: str, report: ReviewReport, stamp: str) -> None:
        """Write a verdict and release its claim."""

    def reopen(self, review: Review) -> None:
        """Preserve any verdict in history and start a fresh attempt."""


ReviewTransactions = Callable[[bool], AbstractContextManager[ReviewRepository]]
Clock = Callable[[], datetime]


def utcnow() -> datetime:
    """Return an aware UTC timestamp."""
    return datetime.now(timezone.utc)


def describe(review: Review) -> dict[str, object]:
    """Build public observation metadata without paths or claim tokens."""
    evidence = dict(review.evidence)
    evidence.pop("screenshot_path", None)
    return {
        "id": review.id,
        "first_seen": review.first_seen,
        "last_seen": review.last_seen,
        "observations": review.observations,
        "reviewed_at": review.reviewed_at,
        "attempt": review.attempt,
        "has_original": bool(review.image),
        "has_screenshot": review.has_screenshot,
        **evidence,
    }


@dataclass(frozen=True)
class ListReviewsQuery:
    """The queue state and page to return."""

    state: ReviewFilter
    limit: int
    offset: int


@dataclass(frozen=True)
class ListReviewsQueryHandler:
    """List review metadata at a single point in time."""

    transaction: ReviewTransactions
    clock: Clock = utcnow

    def __call__(self, query: ListReviewsQuery) -> dict[str, object]:
        with self.transaction(False) as repo:
            total, reviews = repo.list(
                query.state,
                int(self.clock().timestamp()),
                query.limit,
                query.offset,
            )
        end = query.offset + len(reviews)
        return {
            "items": [describe(review) for review in reviews],
            "total_count": total,
            "has_more": end < total,
            "next_offset": end if end < total else None,
        }


@dataclass(frozen=True)
class GetReviewQuery:
    """The review whose verdict and history to return."""

    review_id: str


@dataclass(frozen=True)
class GetReviewQueryHandler:
    """Read the verdict and attempt history together."""

    transaction: ReviewTransactions
    clock: Clock = utcnow

    def __call__(self, query: GetReviewQuery) -> dict[str, object]:
        with self.transaction(False) as repo:
            review = repo.get(query.review_id)
            history = repo.history(query.review_id)
        return {
            **describe(review),
            "state": review.state(int(self.clock().timestamp())),
            "history": history,
            "report": review.verdict,
        }


@dataclass(frozen=True)
class ClaimReviewCommand:
    """The requested candidate and duration of the lease."""

    review_id: str | None
    require_screenshot: bool
    lease_seconds: int


@dataclass(frozen=True)
class ClaimReviewCommandHandler:
    """Select and claim a review in one write transaction."""

    transaction: ReviewTransactions
    clock: Clock = utcnow

    def __call__(self, command: ClaimReviewCommand) -> dict[str, object]:
        with self.transaction(True) as repo:
            now = int(self.clock().timestamp())
            review = repo.find_available(
                now, command.review_id, command.require_screenshot
            )
            if review is None:
                return {"claimed": False}
            token = secrets.token_hex(24)
            expires_at = now + command.lease_seconds
            repo.set_claim(review.id, token, expires_at)
        return {
            "claimed": True,
            "claim_token": token,
            "expires_at": expires_at,
            "review": describe(review),
        }


@dataclass(frozen=True)
class RetryReviewCommand:
    """A completed review to reopen or a lease to release."""

    review_id: str
    claim_token: str | None


@dataclass(frozen=True)
class RetryReviewCommandHandler:
    """Reopen a review and retain the previous verdict in one transaction."""

    transaction: ReviewTransactions
    clock: Clock = utcnow

    def __call__(self, command: RetryReviewCommand) -> dict[str, object]:
        with self.transaction(True) as repo:
            review = repo.get(command.review_id)
            review.allow_retry(
                command.claim_token, int(self.clock().timestamp())
            )
            repo.reopen(review)
        return {
            "id": review.id,
            "state": "pending",
            "attempt": review.attempt + 1,
        }


@dataclass(frozen=True)
class SaveReviewCommand:
    """A proposed verdict for a review and its current lease."""

    review_id: str
    verdict: Verdict
    summary: str
    recommendations: list[str]
    model: str
    rubric_version: str
    claim_token: str | None
    issues: list[ReviewIssue] | None
    creative_quality: Verdict | None
    placement_quality: Verdict | None


@dataclass(frozen=True)
class SaveReviewCommandHandler:
    """Validate and save a verdict in a single transaction."""

    transaction: ReviewTransactions
    clock: Clock = utcnow

    def __call__(self, command: SaveReviewCommand) -> dict[str, object]:
        report: ReviewReport = {
            "verdict": command.verdict,
            "summary": command.summary,
            "recommendations": command.recommendations,
            "model": command.model,
            "rubric_version": command.rubric_version,
        }
        if command.issues is not None:
            report["issues"] = command.issues
        if command.creative_quality is not None:
            report["creative_quality"] = command.creative_quality
        if command.placement_quality is not None:
            report["placement_quality"] = command.placement_quality

        with self.transaction(True) as repo:
            review = repo.get(command.review_id)
            now = self.clock()
            write = review.accept_report(
                report, command.claim_token, int(now.timestamp())
            )
            stamp = review.reviewed_at
            if write:
                stamp = now.isoformat()
                repo.save(command.review_id, report, stamp)
        return {"id": command.review_id, "reviewed_at": stamp}
