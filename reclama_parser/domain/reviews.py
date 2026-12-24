"""Rules for reviewing archived advertising observations."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, TypedDict

Verdict = Literal["ok", "revise", "insufficient_data"]
ReviewState = Literal["pending", "claimed", "done"]
ReviewFilter = Literal["pending", "claimed", "done", "all"]


class _IssueDescription(TypedDict):
    type: str
    description: str


class ReviewIssue(_IssueDescription, total=False):
    """A verdict finding, including the metadata added by current clients."""

    severity: Literal["low", "medium", "high"]
    source: Literal["creative", "placement", "unknown"]
    recommendation: str


class _VerdictSummary(TypedDict):
    verdict: Verdict
    summary: str
    recommendations: list[str]
    model: str
    rubric_version: str


class ReviewReport(_VerdictSummary, total=False):
    """A saved verdict with any optional assessments and findings."""

    issues: list[ReviewIssue]
    creative_quality: Verdict
    placement_quality: Verdict


class ReviewEvidence(TypedDict, total=False):
    """Metadata for an observation, with media fields present when captured."""

    site: str
    source: str
    sha256: str | None
    title: str | None
    advertiser: str | None
    slot: str | None
    layout: dict[str, int | float] | None
    match: str
    screenshot_sha256: str
    screenshot_path: str


class ReviewError(ValueError):
    """An expected refusal in the review workflow."""


@dataclass(frozen=True)
class Review:
    """An archived observation and its current review attempt."""

    id: str
    evidence: ReviewEvidence
    image: str
    first_seen: str
    last_seen: str
    observations: int
    verdict: ReviewReport | None
    reviewed_at: str | None
    attempt: int
    claim_token: str | None
    claim_until: int | None

    @property
    def has_screenshot(self) -> bool:
        """Whether the archive records evidence of the actual placement."""
        return bool(self.evidence.get("screenshot_path"))

    def state(self, now: int) -> ReviewState:
        """Report the current state, taking expiry into account."""
        if self.verdict is not None:
            return "done"
        if self.claim_until is not None and self.claim_until > now:
            return "claimed"
        return "pending"

    def accept_report(
        self,
        report: ReviewReport,
        token: str | None,
        now: int,
    ) -> bool:
        """Validate a report and return whether it needs to be written."""
        materials = (
            ("placement", report.get("placement_quality"), self.has_screenshot),
            ("creative", report.get("creative_quality"), bool(self.image)),
        )
        issue_sources = {
            issue.get("source") for issue in report.get("issues", [])
        }
        for source, quality, available in materials:
            if not available and (
                quality in ("ok", "revise") or source in issue_sources
            ):
                raise ReviewError(
                    f"Недостаточно данных для {source}. "
                    "Укажите insufficient_data."
                )
        if self.verdict is not None:
            if self.verdict != report:
                raise ReviewError(
                    "Вердикт уже записан. Проверьте его через ads_get_review."
                )
            return False
        self._verify_claim(token, now)
        return True

    def allow_retry(self, token: str | None, now: int) -> None:
        """Check whether to reopen a verdict or release an active claim."""
        state = self.state(now)
        if state == "done":
            if token:
                raise ReviewError(
                    "Задание уже завершено. Проверьте ads_get_review."
                )
        elif state == "claimed":
            self._verify_claim(token, now)
        else:
            raise ReviewError("Задание уже доступно через ads_claim_review.")

    def _verify_claim(self, token: str | None, now: int) -> None:
        if self.claim_token:
            if self.state(now) != "claimed" or token != self.claim_token:
                raise ReviewError(
                    "Бронь истекла или принадлежит другому клиенту. "
                    "Повторите ads_claim_review."
                )
        elif token or self.attempt > 1:
            raise ReviewError(
                "Получите актуальную бронь через ads_claim_review."
            )


@dataclass(frozen=True)
class ReviewObservation:
    """One observation that has enough archived material to enter the queue."""

    id: str
    evidence_json: str
    image: str
    captured_at: str

    @classmethod
    def from_card(
        cls,
        card: Mapping[str, object],
        *,
        site: str,
        source: str,
        captured_at: str,
    ) -> ReviewObservation | None:
        """Derive queue identity from the observed placement and materials."""
        image = card.get("image_path")
        screenshot = card.get("screenshot_path")
        if not card.get("match") or not (image or screenshot):
            return None
        evidence = {
            field: card.get(field)
            for field in (
                "sha256",
                "title",
                "advertiser",
                "slot",
                "layout",
                "match",
            )
        }
        evidence.update(site=site, source=source)
        if screenshot:
            evidence["screenshot_sha256"] = card["screenshot_sha256"]
            evidence["screenshot_path"] = screenshot
        encoded = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
        return cls(
            hashlib.sha256(encoded.encode()).hexdigest(),
            encoded,
            str(image) if image else "",
            captured_at,
        )
