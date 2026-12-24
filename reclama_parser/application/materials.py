"""Use cases for browsing and exporting review materials."""

from dataclasses import dataclass
from typing import Callable, Literal

from reclama_parser.application.reviews import ReviewTransactions, describe
from reclama_parser.domain.reviews import Review, ReviewError


@dataclass(frozen=True)
class Material:
    """Image bytes and media type returned by the file adapter."""

    data: bytes
    mime_type: str


@dataclass(frozen=True)
class MaterialBlock:
    """A label and an optional image for a review result."""

    label: dict[str, object]
    image: Material | None = None


@dataclass(frozen=True)
class GetReviewGuidelinesQuery:
    """The review whose criteria to return."""

    review_id: str


@dataclass(frozen=True)
class GetReviewGuidelinesQueryHandler:
    """Read the criteria for a review without loading example images."""

    transaction: ReviewTransactions
    read_guidelines: Callable[[Review], dict[str, object]]

    def __call__(self, query: GetReviewGuidelinesQuery) -> dict[str, object]:
        with self.transaction(False) as repo:
            review = repo.get(query.review_id)
        return self.read_guidelines(review)


@dataclass(frozen=True)
class GetReviewMaterialQuery:
    """One raw image in the review's evidence."""

    review_id: str
    role: Literal["original", "screenshot"]


@dataclass(frozen=True)
class GetReviewMaterialQueryHandler:
    """Retrieve the image recorded for the requested evidence role."""

    transaction: ReviewTransactions
    read_image: Callable[[Review, str], Material]

    def __call__(self, query: GetReviewMaterialQuery) -> Material:
        with self.transaction(False) as repo:
            review = repo.get(query.review_id)
        return self.read_image(review, query.role)


@dataclass(frozen=True)
class GetReviewContextQuery:
    """An observation, with the requested components of its review context."""

    review_id: str
    include_evidence: bool = True
    include_guidelines: bool = True
    include_references: bool = True


@dataclass(frozen=True)
class GetReviewContextQueryHandler:
    """Assemble evidence and the matching criteria for a review."""

    transaction: ReviewTransactions
    read_evidence: Callable[[Review], list[MaterialBlock]]
    read_rubric: Callable[
        [Review], tuple[dict[str, object], list[MaterialBlock]]
    ]
    read_guidelines: Callable[[Review], dict[str, object]]

    def __call__(self, query: GetReviewContextQuery) -> list[MaterialBlock]:
        with self.transaction(False) as repo:
            review = repo.get(query.review_id)
        blocks = self.read_evidence(review) if query.include_evidence else []
        if query.include_references:
            rules, references = self.read_rubric(review)
        else:
            rules = self.read_guidelines(review)
            references = []
        if query.include_guidelines:
            blocks.append(MaterialBlock({"role": "guidelines", **rules}))
        blocks.extend(references)
        return blocks


@dataclass(frozen=True)
class CompareCreativesQuery:
    """The two independent reviews to compare."""

    first_id: str
    second_id: str


@dataclass(frozen=True)
class CompareCreativesQueryHandler:
    """Return labels and available evidence for two different reviews."""

    transaction: ReviewTransactions
    read_evidence: Callable[[Review], list[MaterialBlock]]

    def __call__(self, query: CompareCreativesQuery) -> list[MaterialBlock]:
        if query.first_id == query.second_id:
            raise ReviewError("Выберите два разных задания.")
        with self.transaction(False) as repo:
            first = repo.get(query.first_id)
            second = repo.get(query.second_id)
        first_info, second_info = describe(first), describe(second)
        first_layout, second_layout = (
            first_info["layout"],
            second_info["layout"],
        )
        comparison = MaterialBlock(
            {
                "same_original": (
                    first_info["sha256"] == second_info["sha256"]
                    if first.image and second.image
                    else None
                ),
                "same_layout": (
                    first_layout == second_layout
                    if first_layout and second_layout
                    else None
                ),
            }
        )
        return [
            comparison,
            *self.read_evidence(first),
            *self.read_evidence(second),
        ]


@dataclass(frozen=True)
class ExportReviewCommand:
    """The review to render as an HTML report."""

    review_id: str


@dataclass(frozen=True)
class ExportReviewCommandHandler:
    """Read the current review and write a report using the exporter."""

    transaction: ReviewTransactions
    export: Callable[[Review], dict[str, object]]

    def __call__(self, command: ExportReviewCommand) -> dict[str, object]:
        with self.transaction(False) as repo:
            review = repo.get(command.review_id)
        return self.export(review)
