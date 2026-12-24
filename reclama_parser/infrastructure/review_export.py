"""Generate a self-contained HTML report from a single archived observation."""

import base64
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from reclama_parser.domain.reviews import Review, ReviewError
from reclama_parser.infrastructure.archive_files import write_atomic
from reclama_parser.infrastructure.materials import archived

VERDICTS = {
    "ok": "Всё в порядке",
    "revise": "Требуется доработка",
    "insufficient_data": "Недостаточно данных",
    "pending": "Ожидает проверки",
}
SEVERITIES = {"low": "Низкая", "medium": "Средняя", "high": "Высокая"}
SOURCES = {
    "creative": "Исходник",
    "placement": "Размещение",
    "unknown": "Источник не определён",
}

STYLE = """
* { box-sizing: border-box; }
body { margin: 0;
  background: #f3f5f7;
  color: #17212b;
  font: 16px/1.6 system-ui, sans-serif;
  }
main { width: min(100% - 32px, 1056px); margin: 40px auto; }
header { margin-bottom: 24px; }
h1, h2, p { margin: 0; }
h1 { font-size: clamp(24px, 4vw, 36px); line-height: 1.2; margin-bottom: 8px; }
h2 { font-size: 19px; margin-bottom: 8px; }
p + p { margin-top: 8px; }
.meta { color: #506070; overflow-wrap: anywhere; }
.media { display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  }
figure, .review { margin: 0;
  padding: 20px;
  border: 1px solid #d6dfe7;
  border-radius: 12px;
  background: white;
  }
figcaption { font-weight: 650; margin-bottom: 12px; }
img { display: block;
  width: auto;
  height: auto;
  max-width: 100%;
  margin: 0 auto;
  border-radius: 4px;
  }
.empty { padding: 24px 12px;
  border: 1px dashed #c3ced8;
  border-radius: 8px;
  color: #506070;
  text-align: center;
  }
.review { margin-top: 16px; }
.review aside { font-weight: 650; color: #334455; margin: 0 0 8px; }
.review section + section { border-top: 1px solid #e1e6eb;
  margin-top: 20px;
  padding-top: 16px;
  }
.status { display: inline-block;
  font-weight: 700;
  padding: 2px 10px;
  border-radius: 6px;
  background: #e6ecf1;
  }
.status.ok { background: #e0f3e7; color: #164a2b; }
.status.revise { background: #ffecd7; color: #703b12; }
ul { padding-left: 22px; margin: 0; }
li + li { margin-top: 8px; }
footer { margin-top: 16px; }
@media (max-width: 640px) { .media { grid-template-columns: 1fr;
  } main { margin-top: 24px;
  } }
"""


def _media_panel(
    root: Path, review: Review, role: str, label: str, missing: str
) -> tuple[str, bool]:
    try:
        picture = archived(root, review, role)
    except ReviewError:
        return (
            f"<figure><figcaption>{label}</figcaption>"
            f'<p class="empty">{missing}</p></figure>',
            False,
        )
    encoded = base64.b64encode(picture.data).decode()
    return (
        f"<figure><figcaption>{label}</figcaption>"
        f'<img src="data:{picture.mime_type};base64,{encoded}" '
        f'alt="{label}"></figure>'
    ), True


def _bullet_list(entries: list[str], fallback: str) -> str:
    if not entries:
        return f'<p class="meta">{fallback}</p>'
    return "<ul>" + "".join(f"<li>{entry}</li>" for entry in entries) + "</ul>"


def export_review(root: Path, review: Review) -> dict[str, object]:
    """Write the local HTML export for the review's current attempt."""
    info = review.evidence
    report = review.verdict
    screenshot, has_screenshot = _media_panel(
        root,
        review,
        "screenshot",
        "Как реклама выглядит на сайте",
        "Скриншот карточки недоступен.",
    )
    original, has_original = _media_panel(
        root,
        review,
        "original",
        "Исходная картинка",
        "Исходная картинка недоступна.",
    )
    verdict = report["verdict"] if report else "pending"
    verdict_label = VERDICTS[verdict]
    site = urlsplit(info["site"]).hostname or info["site"]
    metadata = " · ".join(filter(None, (info["advertiser"], site)))
    title = escape(info["title"] or "Рекламное объявление")
    placement = (
        "Недостаточно данных"
        if not has_screenshot
        else VERDICTS.get(
            report.get("placement_quality") if report else None,
            "Отдельная оценка отсутствует",
        )
    )
    creative = (
        "Недостаточно данных"
        if not has_original
        else VERDICTS.get(
            report.get("creative_quality") if report else None,
            "Отдельная оценка отсутствует",
        )
    )
    summary = (
        escape(report["summary"]) if report else "Оценка ещё не сохранена."
    )
    issues = []
    suggestions = list(report["recommendations"]) if report else []
    for issue in report.get("issues", []) if report else []:
        source = SOURCES[issue["source"]]
        severity = SEVERITIES[issue["severity"]]
        detail = f"{source} · {severity} важность"
        issues.append(
            f"{escape(issue['description'])}<br>"
            f'<small class="meta">{escape(detail)}</small>'
        )
        improvement = issue.get("recommendation")
        if improvement and improvement not in suggestions:
            suggestions.append(improvement)
    if verdict == "ok":
        no_issues = "Замечаний по проверенным материалам нет."
    elif verdict == "revise":
        no_issues = "Замечание приведено в описании вердикта."
    else:
        no_issues = "Подтверждённых замечаний пока нет."
    issue_list = _bullet_list(issues, no_issues)
    suggestions_list = _bullet_list(
        [escape(s) for s in suggestions], "Предложений пока нет."
    )
    footer = ""
    if report:
        footer = escape(
            " · ".join(
                (
                    report["model"],
                    report["rubric_version"],
                    review.reviewed_at or "",
                )
            )
        )
    path = root / "reports" / f"{review.id}-{review.attempt}-{verdict}.html"
    if path.parent.resolve() != path.parent:
        raise ReviewError("Папка отчётов должна находиться внутри архива.")
    html = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; img-src data:; style-src 'unsafe-inline';
                 base-uri 'none'; form-action 'none'">
  <title>{title}</title>
  <style>{STYLE}</style>
</head>
<body>
<main>
  <header><h1>{title}</h1><p class="meta">{escape(metadata)}</p></header>
  <div class="media">{screenshot}{original}</div>
  <div class="review">
    <section>
      <h2>Вердикт</h2>
      <aside class="status {verdict}">{verdict_label}</aside>
      <p>{summary}</p>
      <p class="meta">Размещение — {placement}. Исходник — {creative}.</p>
    </section>
    <section><h2>Замечания</h2>{issue_list}</section>
    <section><h2>Предложения по улучшению</h2>{suggestions_list}</section>
  </div>
  <footer class="meta">{footer}</footer>
</main>
</body>
</html>
"""
    try:
        write_atomic(path, html.encode("utf-8"))
    except OSError as exc:
        raise ReviewError("Не удалось сохранить HTML-отчёт в архиве.") from exc
    return {
        "review_id": review.id,
        "report_path": str(path),
        "verdict": verdict,
        "verdict_label": verdict_label,
        "has_screenshot": has_screenshot,
        "has_original": has_original,
    }
