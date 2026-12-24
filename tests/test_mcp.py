import asyncio
import base64
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from mcp import Client, StdioServerParameters

import reclama_parser.bootstrap.native_host as host
from reclama_parser.application.reports import (
    GetReportQuery,
    GetReportQueryHandler,
)
from reclama_parser.application.reviews import (
    ClaimReviewCommand,
    ClaimReviewCommandHandler,
)
from reclama_parser.config import PROJECT
from reclama_parser.infrastructure.sqlite import (
    SQLiteReviewStore,
    database,
    enqueue,
)
from tests.fixtures import (
    ADVERTISER,
    CAMPAIGN,
    PNG,
    import_card,
    write_reference_examples,
)


def fixture(root):
    card = {
        "title": "Offer",
        "match": "advertiser_domain",
        "advertiser": "ads.example.org",
        "image_url": "https://cdn.test/a.png?secret=x",
        "click_url": "https://click.test/?secret=y",
        "slot": "sidebar",
        "layout": {"image_width": 300, "image_height": 100},
    }
    with (
        patch.object(host, "ARCHIVE", root),
        patch.object(host, "download_image", return_value=PNG),
    ):
        for site, source, width, n in [
            ("news.test", "viewed", 300, 2),
            ("news.test", "viewed", 140, 1),
            ("news.test", "scheduled", 300, 1),
            ("weather.test", "viewed", 240, 3),
        ]:
            card["layout"]["image_width"] = width
            for _ in range(n):
                host.archive(
                    {
                        "page": "https://" + site + "/secret?q=1",
                        "source": source,
                        "cards": [card],
                    }
                )


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture(root)
            params = StdioServerParameters(
                command=sys.executable,
                args=["-B", str(PROJECT / "ads_mcp.py")],
                env={"ADS_ARCHIVE": tmp},
            )
            async with Client(params) as client:
                tools = await client.list_tools()
                self.assertEqual(
                    {tool.name for tool in tools.tools},
                    {
                        "ads_list_reviews",
                        "ads_get_review",
                        "ads_claim_review",
                        "ads_retry_review",
                        "ads_get_image",
                        "ads_get_screenshot",
                        "ads_get_references",
                        "ads_get_guidelines",
                        "ads_get_review_context",
                        "ads_save_review",
                        "ads_list_issues",
                        "ads_get_report",
                        "ads_get_statistics",
                        "ads_compare_creatives",
                        "ads_export_review",
                    },
                )
                listed = await client.call_tool(
                    "ads_list_reviews", {"limit": 2}
                )
                self.assertFalse(listed.is_error, listed.content)
                data = listed.structured_content
                self.assertEqual(data["total_count"], 4)
                self.assertEqual(data["next_offset"], 2)
                self.assertEqual(data["items"][0]["observations"], 2)
                self.assertNotIn("secret", str(data))
                key = {"review_id": data["items"][0]["id"]}
                image = await client.call_tool("ads_get_image", key)
                self.assertFalse(image.is_error, image.content)
                self.assertEqual(image.content[0].type, "image")
                self.assertEqual(base64.b64decode(image.content[0].data), PNG)
                invalid = await client.call_tool(
                    "ads_get_image", {"review_id": "../file"}
                )
                self.assertTrue(invalid.is_error)
                report = dict(
                    **key,
                    summary="Mock review",
                    verdict="revise",
                    model="fixture",
                    rubric_version="test",
                    recommendations=["Bigger text"],
                )
                for _ in range(2):
                    saved = await client.call_tool("ads_save_review", report)
                    self.assertFalse(saved.is_error, saved.content)
                conflict = await client.call_tool(
                    "ads_save_review", dict(report, verdict="ok")
                )
                self.assertTrue(conflict.is_error)
                done = await client.call_tool("ads_get_review", key)
                self.assertEqual(
                    done.structured_content["report"]["verdict"], "revise"
                )
                pending = await client.call_tool("ads_list_reviews", {})
                self.assertEqual(pending.structured_content["total_count"], 3)

    async def test_materials_claim_history_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / "original.png"
            original.write_bytes(PNG)
            references = root / "references"
            good, shot = write_reference_examples(references)
            args = (
                root,
                "https://news.test/private?secret=x",
                ADVERTISER,
                CAMPAIGN,
            )
            review_id = import_card(*args, shot, original)
            self.assertEqual(import_card(*args, shot, original), review_id)
            other = import_card(*args, good)
            key = {"review_id": review_id}
            config = json.loads((PROJECT / "opencode.json").read_text())
            cmd = config["mcp"]["servers"]["ads"]["command"]
            # Use paths for this checkout, including CI copies of the project.
            params = StdioServerParameters(
                command=sys.executable,
                args=[*cmd[1:-1], str(PROJECT / "ads_mcp.py")],
                env={"ADS_ARCHIVE": tmp, "ADS_REFERENCES": str(references)},
            )
            async with Client(params) as a, Client(params) as b:

                async def call(tool, **kw):
                    result = await a.call_tool("ads_" + tool, kw)
                    self.assertFalse(result.is_error, result.content[0].type)
                    return result.structured_content or result.content

                results = await asyncio.gather(
                    a.call_tool("ads_claim_review", key),
                    b.call_tool("ads_claim_review", key),
                )
                claimed = [
                    r.structured_content
                    for r in results
                    if r.structured_content["claimed"]
                ]
                self.assertEqual(len(claimed), 1)
                token = claimed[0]["claim_token"]
                self.assertNotIn(
                    token, str(await call("list_reviews", state="claimed"))
                )
                self.assertEqual((await call("list_reviews"))["total_count"], 1)
                self.assertEqual(
                    (await call("get_guidelines", **key))["project"], CAMPAIGN
                )
                refs = await call("get_references", **key)
                self.assertEqual(
                    [
                        json.loads(r.text)["verdict"]
                        for r in refs
                        if r.type == "text"
                    ],
                    ["ok", "revise"],
                )
                context = await call("get_review_context", **key)
                self.assertEqual(
                    [
                        json.loads(c.text)["role"]
                        for c in context
                        if c.type == "text"
                    ],
                    [
                        "observation",
                        "original",
                        "screenshot",
                        "guidelines",
                        "reference",
                        "reference",
                    ],
                )
                self.assertNotIn(
                    "secret",
                    "".join(c.text for c in context if c.type == "text"),
                )
                images = [
                    base64.b64decode(c.data)
                    for c in context
                    if c.type == "image"
                ]
                self.assertEqual(
                    images,
                    [
                        PNG,
                        shot.read_bytes(),
                        good.read_bytes(),
                        shot.read_bytes(),
                    ],
                )
                self.assertEqual(
                    base64.b64decode(
                        (await call("get_screenshot", **key))[0].data
                    ),
                    shot.read_bytes(),
                )
                self.assertTrue(
                    (
                        await a.call_tool("ads_get_image", {"review_id": other})
                    ).is_error
                )
                compare = await call(
                    "compare_creatives", first_id=review_id, second_id=other
                )
                self.assertEqual(sum(r.type == "image" for r in compare), 3)
                issue = dict(
                    type="logo_overlap",
                    severity="high",
                    source="placement",
                    description="Меню перекрывает логотип",
                    recommendation="Сместить логотип",
                )
                report = dict(
                    **key,
                    summary="Перекрытие",
                    verdict="revise",
                    model="fixture",
                    rubric_version="logo_visibility_v1",
                    recommendations=["Сместить логотип"],
                    issues=[issue],
                    creative_quality="ok",
                    placement_quality="revise",
                )
                self.assertTrue(
                    (await b.call_tool("ads_save_review", report)).is_error
                )
                self.assertTrue(
                    (await b.call_tool("ads_retry_review", key)).is_error
                )
                await call("save_review", **report, claim_token=token)
                presentation = await call("export_review", **key)
                html = Path(presentation["report_path"]).read_text()
                self.assertEqual(presentation["verdict"], "revise")
                screenshot_at = html.index(
                    base64.b64encode(shot.read_bytes()).decode()
                )
                original_at = html.index(base64.b64encode(PNG).decode())
                self.assertLess(screenshot_at, original_at)
                self.assertLess(original_at, html.index("<h2>Вердикт</h2>"))
                self.assertIn("Меню перекрывает логотип", html)
                self.assertEqual(html.count("Сместить логотип"), 1)
                self.assertNotIn("secret", html)
                pending_report = await call("export_review", review_id=other)
                self.assertEqual(pending_report["verdict"], "pending")
                self.assertIn(
                    "Исходная картинка недоступна",
                    Path(pending_report["report_path"]).read_text(),
                )
                stats = await call("get_statistics")
                self.assertEqual(stats["observations"], 3)
                self.assertEqual(stats["reviews"], 2)
                self.assertEqual(stats["by_issue"], {"logo_overlap": 1})
                self.assertEqual(
                    (await call("get_report", end="2000-01-01"))["statistics"][
                        "observations"
                    ],
                    0,
                )
                self.assertEqual(
                    (await call("list_issues", issue_type="logo_overlap"))[
                        "items"
                    ][0]["review_id"],
                    review_id,
                )
                self.assertTrue(
                    (
                        await a.call_tool(
                            "ads_get_report", {"start": "2026-02-31"}
                        )
                    ).is_error
                )
                await call("retry_review", **key)
                self.assertTrue(
                    (
                        await a.call_tool(
                            "ads_save_review", dict(report, claim_token=token)
                        )
                    ).is_error
                )
                fresh = await call(
                    "claim_review", **key, require_screenshot=True
                )
                await call(
                    "save_review",
                    **dict(report, rubric_version="v2"),
                    claim_token=fresh["claim_token"],
                )
                row = await call("get_review", **key)
                self.assertEqual(
                    row["history"][0]["report"]["rubric_version"],
                    "logo_visibility_v1",
                )
                self.assertEqual(row["report"]["rubric_version"], "v2")
                self.assertEqual(row["state"], "done")
                digest = hashlib.sha256(shot.read_bytes()).hexdigest()
                (root / "screenshots" / f"{digest}.png").write_bytes(PNG)
                self.assertTrue(
                    (await a.call_tool("ads_get_screenshot", key)).is_error
                )

    async def test_missing_and_unrelated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture(root)
            params = StdioServerParameters(
                command=sys.executable,
                args=["-B", str(PROJECT / "ads_mcp.py")],
                env={"ADS_ARCHIVE": tmp},
            )
            async with Client(params) as client:
                none = await client.call_tool(
                    "ads_claim_review", {"require_screenshot": True}
                )
                self.assertFalse(none.structured_content["claimed"])
                job = (
                    await client.call_tool("ads_claim_review", {})
                ).structured_content
                key = {"review_id": job["review"]["id"]}
                context = await client.call_tool("ads_get_review_context", key)
                self.assertEqual(
                    sum(c.type == "image" for c in context.content), 1
                )
                self.assertEqual(
                    json.loads(context.content[0].text)["placement_evidence"],
                    "insufficient_data",
                )
                self.assertTrue(
                    (await client.call_tool("ads_get_screenshot", key)).is_error
                )
                report = dict(
                    **key,
                    summary="test",
                    verdict="ok",
                    model="test",
                    rubric_version="v1",
                    recommendations=[],
                    placement_quality="ok",
                    claim_token=job["claim_token"],
                )
                self.assertTrue(
                    (await client.call_tool("ads_save_review", report)).is_error
                )
                released = await client.call_tool(
                    "ads_retry_review",
                    dict(**key, claim_token=job["claim_token"]),
                )
                self.assertEqual(
                    released.structured_content["state"], "pending"
                )
                claimed = (
                    await client.call_tool("ads_claim_review", key)
                ).structured_content
                report.update(
                    placement_quality="insufficient_data",
                    creative_quality="ok",
                    claim_token=claimed["claim_token"],
                    summary="Разметка <script> как текст",
                )
                self.assertFalse(
                    (await client.call_tool("ads_save_review", report)).is_error
                )
                export = (
                    await client.call_tool("ads_export_review", key)
                ).structured_content
                html = Path(export["report_path"]).read_text()
                self.assertFalse(export["has_screenshot"])
                self.assertIn("Скриншот карточки недоступен", html)
                self.assertIn("Всё в порядке", html)
                self.assertIn("Замечаний по проверенным материалам нет", html)
                self.assertIn("&lt;script&gt;", html)
                self.assertNotIn("<script>", html)

    async def test_background_capture_reaches_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            screenshot = b"\xff\xd8\xffmock"
            card = {
                "title": "Offer",
                "match": "advertiser_domain",
                "advertiser": "ads.example.org",
                "image_url": "https://cdn.test/a.png",
                "screenshot": base64.b64encode(screenshot).decode(),
            }
            with (
                patch.object(host, "ARCHIVE", root),
                patch.object(host, "download_image", return_value=PNG),
            ):
                result = host.archive(
                    {
                        "page": "https://news.test/",
                        "source": "scheduled",
                        "cards": [card],
                    }
                )
            self.assertEqual((result["images"], result["screenshots"]), (1, 1))
            params = StdioServerParameters(
                command=sys.executable,
                args=["-B", str(PROJECT / "ads_mcp.py")],
                env={"ADS_ARCHIVE": tmp},
            )
            async with Client(params) as client:
                claimed = (
                    await client.call_tool(
                        "ads_claim_review", {"require_screenshot": True}
                    )
                ).structured_content
                self.assertTrue(claimed["claimed"])
                key = {"review_id": claimed["review"]["id"]}
                result = await client.call_tool("ads_get_review_context", key)
                self.assertEqual(
                    [
                        base64.b64decode(b.data)
                        for b in result.content
                        if b.type == "image"
                    ],
                    [PNG, screenshot],
                )
                report = (
                    await client.call_tool("ads_export_review", key)
                ).structured_content
                self.assertTrue(
                    report["has_screenshot"] and report["has_original"]
                )
                html = Path(report["report_path"]).read_text()
                self.assertIn(
                    "data:image/jpeg;base64," + card["screenshot"], html
                )
                self.assertIn(
                    "data:image/png;base64," + base64.b64encode(PNG).decode(),
                    html,
                )

    def test_existing_database_and_lease_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conn = sqlite3.connect(root / "reviews.sqlite3")
            conn.execute("""CREATE TABLE reviews (id TEXT PRIMARY KEY, evidence TEXT NOT NULL, image TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, observations INTEGER NOT NULL,
                verdict TEXT, reviewed_at TEXT)""")
            conn.execute(
                "INSERT INTO reviews VALUES ('old','{}','file','2026-12-18','2026-12-18',2,NULL,NULL)"
            )
            conn.commit()
            conn.close()
            transaction = SQLiteReviewStore(root).transaction
            command = ClaimReviewCommand(None, False, 30)
            results = []
            for stamp in (100, 110, 130):
                fixed_now = datetime.fromtimestamp(stamp, timezone.utc)
                handler = ClaimReviewCommandHandler(
                    transaction, lambda fixed_now=fixed_now: fixed_now
                )
                results.append(handler(command))
            first, during_lease, second = results
            self.assertFalse(during_lease["claimed"])
            self.assertNotEqual(first["claim_token"], second["claim_token"])
            with database(root) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT observations FROM daily_counts"
                    ).fetchone()[0],
                    2,
                )

    def test_dates_and_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day in ("2026-12-03", "2026-12-01", "2026-12-03"):
                card = dict(
                    match="advertiser",
                    advertiser="Бренд",
                    sha256="test",
                    image_path="images/test.png",
                )
                enqueue(
                    root,
                    dict(
                        page="https://news.test/",
                        source="viewed",
                        cards=[card],
                        captured_at=day + "T12:00:00+00:00",
                    ),
                )
            with database(root) as conn:
                row = conn.execute(
                    "SELECT first_seen, last_seen FROM reviews"
                ).fetchone()
                self.assertEqual(
                    tuple(row),
                    ("2026-12-01T12:00:00+00:00", "2026-12-03T12:00:00+00:00"),
                )
            report_handler = GetReportQueryHandler(
                SQLiteReviewStore(root).observations
            )
            report = report_handler(
                GetReportQuery("2026-12-03", "2026-12-03", "бренд", limit=20)
            )["statistics"]
            self.assertEqual(
                (report["reviews"], report["observations"]), (1, 2)
            )
            self.assertEqual(
                report_handler(GetReportQuery(None, None, None))["statistics"][
                    "observations"
                ],
                3,
            )
            self.assertEqual(
                report_handler(GetReportQuery(None, None, "Другой"))[
                    "statistics"
                ]["observations"],
                0,
            )
