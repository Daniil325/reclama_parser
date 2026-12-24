"""Reporting over UTC observation dates and the current review verdicts."""

from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date

from reclama_parser.domain.reviews import Review, ReviewError, ReviewIssue


def _period(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ReviewError("Укажите дату в формате YYYY-MM-DD.") from exc


@dataclass(frozen=True)
class GetReportQuery:
    """Filters for statistics and the page of current issues."""

    start: str | None
    end: str | None
    advertiser: str | None
    issue_type: str | None = None
    limit: int = 0
    offset: int = 0


@dataclass(frozen=True)
class GetReportQueryHandler:
    """Calculate statistics and current issues from the review read model."""

    observations: Callable[
        [str | None, str | None],
        AbstractContextManager[Iterator[tuple[Review, int]]],
    ]

    def __call__(self, query: GetReportQuery) -> dict[str, dict[str, object]]:
        start, end = _period(query.start), _period(query.end)
        if start is not None and end is not None and start > end:
            raise ReviewError("Начало периода позже его окончания.")

        totals: Counter[str] = Counter()
        sites: Counter[str] = Counter()
        verdicts: Counter[str] = Counter()
        problems: Counter[str] = Counter()
        items = []
        originals = set()
        advertiser = (
            query.advertiser.strip().casefold() if query.advertiser else None
        )
        with self.observations(start, end) as rows:
            for review, observations in rows:
                evidence = review.evidence
                brand = evidence.get("advertiser") or ""
                if (
                    advertiser is not None
                    and advertiser != brand.strip().casefold()
                ):
                    continue
                report = review.verdict
                verdict = report["verdict"] if report else "unreviewed"
                verdicts[verdict] += 1
                totals["reviews"] += 1
                totals["observations"] += observations
                totals["with_screenshot"] += int(review.has_screenshot)
                sites[evidence["site"]] += observations
                if evidence.get("sha256"):
                    originals.add(evidence["sha256"])

                issues: list[ReviewIssue] = (
                    report.get("issues", []) if report else []
                )
                if not issues and report and verdict == "revise":
                    issues = [
                        {
                            "type": "unspecified",
                            "description": report["summary"],
                        }
                    ]
                for issue in issues:
                    if query.issue_type and issue["type"] != query.issue_type:
                        continue
                    if (
                        query.offset
                        <= totals["issues"]
                        < query.offset + query.limit
                    ):
                        items.append(
                            {
                                "review_id": review.id,
                                "site": evidence["site"],
                                "title": evidence["title"],
                                "advertiser": evidence["advertiser"],
                                "observations": observations,
                                **issue,
                            }
                        )
                    problems[issue["type"]] += 1
                    totals["issues"] += 1

        next_offset = query.offset + len(items)
        return {
            "statistics": {
                "start": start,
                "end": end,
                "advertiser": query.advertiser,
                "observations": totals["observations"],
                "reviews": totals["reviews"],
                "unique_originals": len(originals),
                "with_screenshot": totals["with_screenshot"],
                "by_verdict": dict(verdicts),
                "by_issue": dict(problems),
                "top_sites_by_observations": dict(sites.most_common(20)),
            },
            "issues": {
                "items": items,
                "total_count": totals["issues"],
                "has_more": next_offset < totals["issues"],
                "next_offset": next_offset
                if next_offset < totals["issues"]
                else None,
            },
        }
