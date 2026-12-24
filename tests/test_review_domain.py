"""Domain rules for evidence, leases and verdict transitions."""

import unittest
from dataclasses import replace

from reclama_parser.domain.reviews import Review, ReviewError, ReviewReport


class ReviewRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.review = Review(
            id="review",
            evidence={},
            image="images/original.png",
            first_seen="2026-12-24T09:00:00+00:00",
            last_seen="2026-12-24T09:00:00+00:00",
            observations=1,
            verdict=None,
            reviewed_at=None,
            attempt=1,
            claim_token="current",
            claim_until=100,
        )
        self.report: ReviewReport = {
            "verdict": "ok",
            "summary": "Проверено",
            "recommendations": [],
            "model": "fixture",
            "rubric_version": "v1",
        }

    def test_placement_requires_a_screenshot(self) -> None:
        with self.assertRaisesRegex(ReviewError, "placement"):
            self.review.accept_report(
                {**self.report, "placement_quality": "ok"}, "current", 99
            )
        report: ReviewReport = {
            **self.report,
            "placement_quality": "insufficient_data",
        }
        with self.assertRaisesRegex(ReviewError, "placement"):
            self.review.accept_report(
                {
                    **report,
                    "issues": [
                        {
                            "type": "overlap",
                            "description": "Перекрытие",
                            "source": "placement",
                        }
                    ],
                },
                "current",
                99,
            )
        self.assertTrue(self.review.accept_report(report, "current", 99))
        with_screenshot = replace(
            self.review, evidence={"screenshot_path": "screenshots/card.jpg"}
        )
        self.assertTrue(
            with_screenshot.accept_report(
                {**self.report, "placement_quality": "revise"}, "current", 99
            )
        )

    def test_expired_or_foreign_claim_cannot_save_or_release(self) -> None:
        for token, now in (("current", 100), ("foreign", 99)):
            with self.subTest(token=token, now=now):
                with self.assertRaises(ReviewError):
                    self.review.accept_report(self.report, token, now)
                with self.assertRaises(ReviewError):
                    self.review.allow_retry(token, now)
        self.review.allow_retry("current", 99)

    def test_identical_report_can_be_replayed(self) -> None:
        done = replace(self.review, verdict=self.report)
        self.assertFalse(done.accept_report(self.report, "current", 100))
        with self.assertRaisesRegex(ReviewError, "уже записан"):
            done.accept_report(
                {**self.report, "verdict": "revise"}, "current", 100
            )
        with self.assertRaises(ReviewError):
            done.allow_retry("current", 100)
        done.allow_retry(None, 100)
