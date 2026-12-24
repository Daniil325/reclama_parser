"""Read only local evidence. Never use a model-supplied path or URL."""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from reclama_parser.application.materials import Material, MaterialBlock
from reclama_parser.application.reviews import describe
from reclama_parser.domain.reviews import Review, ReviewError
from reclama_parser.infrastructure.archive_files import MAX_IMAGE, image_type

GENERAL = {
    "rubric_version": "general_v1",
    "criterion": (
        "Оцени композицию и читаемость. "
        "Проверяй обрезку и перекрытия только по снимку карточки."
    ),
    "insufficient_data": (
        "Если нужного изображения нет, укажи, каких данных не хватает."
    ),
}


def read_local(path: Path, parent: Path, limit: int) -> bytes:
    """Read a bounded file directly inside the given directory."""
    try:
        if (
            path.resolve().parent != parent
            or not path.is_file()
            or path.stat().st_size > limit
        ):
            raise ReviewError(
                "Материал недоступен. Проверьте архив и размер файла."
            )
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ReviewError("Превышен размер файла.")
        return raw
    except (OSError, RuntimeError) as exc:
        raise ReviewError("Ошибка чтения локального материала.") from exc


def image(path: Path, parent: Path, digest: str | None = None) -> Material:
    """Read a supported local image and verify its digest when supplied."""
    raw = read_local(path, parent, MAX_IMAGE)
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise ReviewError("Контрольная сумма изображения изменилась.")
    try:
        kind = image_type(raw)
    except ValueError as exc:
        raise ReviewError("Неподдерживаемый формат изображения.") from exc
    mime = "image/" + ("jpeg" if kind == "jpg" else kind)
    return Material(data=raw, mime_type=mime)


def archived(root: Path, review: Review, role: str) -> Material:
    """Read the exact original or screenshot associated with the review."""
    evidence = review.evidence
    if role == "original":
        name, digest = review.image, evidence.get("sha256")
        folder = "images"
    else:
        name, digest = (
            evidence.get("screenshot_path"),
            evidence.get("screenshot_sha256"),
        )
        folder = "screenshots"
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(digest, str)
        or not digest
    ):
        raise ReviewError(
            f"Материал {role} отсутствует. Проверьте ads_get_review."
        )
    return image(root / name, root / folder, digest)


def evidence_blocks(root: Path, review: Review) -> list[MaterialBlock]:
    """Read the available evidence with labels in transport order."""
    info = describe(review)
    placement = "screenshot" if review.has_screenshot else "insufficient_data"
    blocks = [
        MaterialBlock(
            {
                "role": "observation",
                **info,
                "placement_evidence": placement,
            }
        )
    ]
    for role in ("original", "screenshot"):
        if info["has_" + role]:
            blocks.append(
                MaterialBlock(
                    {"role": role, "review_id": review.id},
                    archived(root, review, role),
                )
            )
    return blocks


def guidelines(references: Path, review: Review) -> tuple[Path | None, dict]:
    """Select a uniquely matching rubric or return the general criteria."""
    advertiser = (review.evidence["advertiser"] or "").strip().casefold()
    title = (review.evidence["title"] or "").casefold()
    try:
        host = (
            urlsplit(
                advertiser if "://" in advertiser else "//" + advertiser
            ).hostname
            or ""
        )
    except ValueError:
        host = ""
    matches = []
    for path in sorted(references.glob("*/*/guidelines.json")):
        try:
            rules = json.loads(read_local(path, path.parent, 65536))
            domain = rules["advertiser_domain"].casefold()
            project = rules["project"].casefold()
            if (
                not project
                or not domain
                or not isinstance(rules["examples"], list)
            ):
                raise ValueError
            if not all(
                isinstance(rules[key], str)
                for key in ("rubric_version", "criterion")
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ReviewError(
                "Проверьте структуру guidelines.json в библиотеке эталонов."
            ) from exc
        named = advertiser == project
        same_domain = host == domain or host.endswith("." + domain)
        if named or (
            same_domain
            and re.search(r"(?<!\w)" + re.escape(project) + r"(?!\w)", title)
        ):
            matches.append((path.parent, rules))
    if len(matches) == 1:
        return matches[0]
    return None, {
        **GENERAL,
        "reference_status": "ambiguous" if matches else "unmatched",
        "examples": [],
    }


def reference_blocks(folder: Path | None, rules: dict) -> list[MaterialBlock]:
    """Load at most one positive and one negative example for the rubric."""
    if folder is None:
        return [
            MaterialBlock(
                {
                    "role": "references",
                    "status": rules.get("reference_status", "empty"),
                }
            )
        ]
    blocks = []
    used = set()
    for example in rules["examples"]:
        try:
            verdict = example["verdict"]
            subdir = {"ok": "good", "revise": "bad"}[verdict]
            name = Path(example["file"])
            reason = example["reason"]
            if name.parent != Path(subdir) or not isinstance(reason, str):
                raise ValueError
        except (KeyError, ValueError, TypeError) as exc:
            raise ReviewError(
                "Проверьте file, verdict и reason в examples."
            ) from exc
        if verdict in used:
            continue
        used.add(verdict)
        blocks.append(
            MaterialBlock(
                {"role": "reference", "verdict": verdict, "reason": reason},
                image(folder / name, folder / subdir),
            )
        )
    return blocks or [
        MaterialBlock(
            {
                "role": "references",
                "status": rules.get("reference_status", "empty"),
            }
        )
    ]


def rubric_and_references(
    references: Path,
    review: Review,
) -> tuple[dict[str, object], list[MaterialBlock]]:
    """Read public criteria and examples from the same matching rubric."""
    folder, rules = guidelines(references, review)
    return _public_rules(rules), reference_blocks(folder, rules)


def public_guidelines(references: Path, review: Review) -> dict[str, object]:
    """Read public criteria without loading example images."""
    _, rules = guidelines(references, review)
    return _public_rules(rules)


def _public_rules(rules: dict) -> dict[str, object]:
    return {key: value for key, value in rules.items() if key != "examples"}
