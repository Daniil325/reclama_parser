import base64
import io
import json
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright

import reclama_parser.bootstrap.native_host as host
from reclama_parser.config import PROJECT
from reclama_parser.infrastructure.ad_scanner import collect_ads
from reclama_parser.infrastructure.sqlite import database
from reclama_parser.presentation import native_messaging as transport
from tests.test_ads import MAIL_HTML

URL = "https://www.gismeteo.ru/"
IMAGE = "https://avatars.mds.yandex.net/get-direct/123/pic/y300"
HTML = """<!doctype html><meta charset="utf-8">
  <div data-name="adWrapper"><h2>Light</h2></div>
  <div id="media-middle"><template shadowrootmode="closed">
    <div data-name="adWrapper" data-advertiser="Shop.Example.org" data-ad-id="AA"><h3>Visible</h3></div>
    <div data-name="adWrapper" data-advertiser="notexample.org"><h3>Wrong brand</h3></div>
    <div style="height:2400px"></div>
    <div data-name="adWrapper" data-advertiser="Наша марка" data-ad-id="BB"><h3>Below</h3></div>
  </template></div>
"""

SCHEDULED_HTML = HTML.replace(
    '<div id="media-middle"><template shadowrootmode="closed">',
    """
  <div id="media-middle"><template shadowrootmode="closed">
    <style>
      [data-ad-id] {position:relative;width:320px;height:120px;color:white;background:#183a8c}
      [data-ad-id="BB"] {background:#105a25}
      h3 {margin:0;padding:40px 10px 0}
      .badge {position:absolute;right:0;top:0;width:90px;height:32px;background:#d12020;text-align:center}
    </style>
""",
).replace(
    "<h3>Visible</h3>", '<span class="badge">Реклама</span><h3>Visible</h3>'
)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for setting in (
            patch.object(host, "ARCHIVE", root / "archive"),
            patch.object(transport, "REGISTRY", root / "registry"),
        ):
            setting.start()
            self.addCleanup(setting.stop)
        self.message = {
            "source": "viewed",
            "page": URL + "?private=1",
            "cards": [
                {
                    "match": "advertiser",
                    "image_url": IMAGE,
                    "title": "A",
                    "click_url": "https://example.com/click",
                },
                {"match": "advertiser", "image_url": IMAGE, "title": "B"},
            ],
        }

    def test_images(self):
        with patch.object(
            host, "download_image", return_value=b"\xff\xd8\xffmock"
        ) as fetch:
            result = host.archive(self.message)
            fetch.assert_called_once_with(IMAGE)
            host.archive(self.message)
        data = json.loads((host.ARCHIVE / result["file"]).read_text())
        self.assertEqual(len(list((host.ARCHIVE / "images").iterdir())), 1)
        self.assertEqual(data["page"], URL)
        self.assertEqual([r["title"] for r in data["cards"]], ["A", "B"])
        self.assertEqual(result["images"], 2)

    def test_staging_failure_rolls_back_observations(self):
        message = {**self.message, "cards": self.message["cards"][:1]}
        with patch.object(
            host, "download_image", return_value=b"\xff\xd8\xffmock"
        ):
            with (
                patch.object(host, "write_atomic", side_effect=OSError("disk")),
                self.assertRaises(OSError),
            ):
                host.archive(message)
            with database(host.ARCHIVE) as conn:
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM reviews").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM daily_counts"
                    ).fetchone()[0],
                    0,
                )
            result = host.archive(message)
        self.assertTrue((host.ARCHIVE / result["file"]).is_file())
        with database(host.ARCHIVE) as conn:
            self.assertEqual(
                conn.execute("SELECT observations FROM reviews").fetchone()[0],
                1,
            )

    def test_committed_capture_resumes_publication_without_counting_twice(self):
        message = {
            **self.message,
            "cards": self.message["cards"][:1],
            "capture_id": "d17ddc8d-4c12-4a05-87f0-5418494299e8",
        }
        with patch.object(
            host, "download_image", return_value=b"\xff\xd8\xffmock"
        ) as fetch:
            with patch.object(
                host, "publish_capture", side_effect=OSError("disk")
            ):
                receipt = host.archive(message)
            path = host.ARCHIVE / receipt["file"]
            self.assertFalse(path.exists())
            self.assertTrue(path.with_suffix(".pending").exists())
            self.assertEqual(host.archive(message), receipt)
            fetch.assert_called_once_with(IMAGE)
        self.assertTrue(path.exists())
        self.assertFalse(path.with_suffix(".pending").exists())
        with database(host.ARCHIVE) as conn:
            self.assertEqual(
                conn.execute("SELECT observations FROM reviews").fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT observations FROM daily_counts"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute("SELECT pending FROM capture_receipts").fetchone()[
                    0
                ],
                0,
            )

    def test_scheduled_screenshot(self):
        image = b"\xff\xd8\xffmock"
        card = self.message["cards"][0]
        card["screenshot"] = base64.b64encode(image).decode()
        with patch.object(host, "download_image", return_value=image):
            viewed = host.archive(self.message)
            self.assertEqual(viewed["screenshots"], 0)
            self.assertEqual(
                host.archive(dict(self.message, capture=True))["screenshots"], 1
            )
            self.message["source"] = "scheduled"
            self.message["detected"] = 7
            card["image_url"] = None
            result = host.archive(self.message)
            self.assertEqual(result["screenshots"], 1)
            self.assertEqual(result["detected"], 7)
            data = json.loads((host.ARCHIVE / result["file"]).read_text())
            self.assertEqual(data["detected"], 7)
            captured = data["cards"][0]
            self.assertNotIn("screenshot", captured)
            self.assertEqual(
                (host.ARCHIVE / captured["screenshot_path"]).read_bytes(), image
            )
            self.assertIsNone(captured["image_path"])
            self.assertTrue(captured["review_id"])
            card["screenshot"] = "bad!data"
            self.assertEqual(host.archive(self.message)["screenshots"], 0)
            card.pop("screenshot")
            card["screenshot_error"] = "card_not_fully_visible"
            self.assertEqual(
                host.archive(self.message)["screenshot_errors"],
                ["card_not_fully_visible"],
            )

    def test_disallowed_origins(self):
        for url in [
            "http://localhost:5000",
            "https://127.0.0.1/pic.jpg",
            "https://[::1]/pic",
            "https://x:pass@cdn.example/img",
        ]:
            self.assertIn(
                "image_error",
                host.save_image(host.ARCHIVE, url, fetch=host.download_image),
            )
        self.message["page"] = "file:///private"
        with self.assertRaises(ValueError):
            host.archive(self.message)

    def test_native_messaging(self):
        with redirect_stdout(io.StringIO()):
            transport.register()
        config = json.loads(
            (transport.REGISTRY / (transport.HOST_NAME + ".json")).read_text()
        )
        self.assertEqual(
            config["allowed_origins"], [transport.extension_origin()]
        )
        data = json.dumps(self.message).encode()
        stdin = io.BytesIO(struct.pack("=I", len(data)) + data)
        stdout = io.BytesIO()
        with (
            patch.object(
                transport.sys, "argv", ["host", transport.extension_origin()]
            ),
            patch.object(transport.sys, "stdin") as inp,
            patch.object(transport.sys, "stdout") as out,
            patch.object(transport.os, "umask"),
            patch.object(host, "download_image", side_effect=TimeoutError()),
        ):
            inp.buffer = stdin
            out.buffer = stdout
            host.main()
        (length,) = struct.unpack("=I", stdout.getvalue()[:4])
        self.assertEqual(length, len(stdout.getvalue()) - 4)
        result = json.loads(stdout.getvalue()[4:])
        self.assertEqual((result["count"], result["images"]), (2, 0))


class ChromeExtensionTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_extension(self):
        """Use an isolated Chrome for Testing, mock the website and the native boundary."""
        ext = PROJECT / "extension"
        with tempfile.TemporaryDirectory() as profile:
            async with async_playwright() as pw:
                context = await pw.chromium.launch_persistent_context(
                    profile,
                    channel="chromium",
                    headless=True,
                    args=[
                        f"--disable-extensions-except={ext}",
                        f"--load-extension={ext}",
                    ],
                )
                try:
                    worker = (
                        context.service_workers
                        or [
                            await context.wait_for_event(
                                "serviceworker", timeout=8000
                            )
                        ]
                    )[0]
                    self.assertTrue(
                        worker.url.startswith(transport.extension_origin())
                    )
                    await worker.evaluate("""() => {
                        self.messages = [];
                        self.nativeAttempts = [];
                        chrome.runtime.sendNativeMessage = async (name, value) => {
                            self.nativeAttempts.push(value.capture_id);
                            if (self.nativeAttempts.length === 1) {
                                throw new Error("Mock lost Native Messaging response");
                            }
                            self.messages.push(value);
                            return {ok:true,count:value.cards.length,images:0,
                                    screenshots:value.cards.filter(card => card.screenshot).length};
                        };
                    }""")
                    await context.route(
                        "https://**/*",
                        lambda route: route.fulfill(
                            content_type="text/html", body=HTML
                        ),
                    )
                    loads = {
                        "https://www.gismeteo.ru/": 0,
                        "https://second.test/ads": 0,
                        "https://empty.test/": 0,
                    }
                    no_match = SCHEDULED_HTML.replace(
                        "Shop.Example.org", "other.test"
                    ).replace("Наша марка", "Другая марка")

                    async def scheduled_page(route):
                        url = route.request.url
                        loads[url] += 1
                        empty = url == "https://empty.test/" or (
                            url == "https://second.test/ads" and loads[url] == 1
                        )
                        await route.fulfill(
                            content_type="text/html",
                            body=no_match if empty else SCHEDULED_HTML,
                        )

                    for url in loads:
                        await context.route(url, scheduled_page)
                    settings = await context.new_page()
                    settings.on(
                        "pageerror",
                        lambda e: print("Popup error:", e, flush=True),
                    )
                    await settings.goto(
                        transport.extension_origin() + "popup.html"
                    )
                    await settings.get_by_text(
                        "Укажите домен", exact=False
                    ).wait_for(timeout=3000)
                    await settings.locator("#domains").fill("example.org")
                    await settings.locator("#names").fill("Наша марка")
                    await settings.locator("#sites").fill(
                        "https://www.gismeteo.ru/\nhttps://second.test/ads\nhttps://second.test/ads\nhttps://empty.test/"
                    )
                    await settings.locator("#minutes").fill("90")
                    await settings.locator("#scheduled").check()
                    await settings.locator("button[type=submit]").click()
                    await settings.wait_for_timeout(300)
                    self.assertEqual(
                        await settings.locator("#message").inner_text(),
                        "Настройки сохранены",
                    )
                    self.assertEqual(
                        await worker.evaluate(
                            "chrome.alarms.get(COLLECT).then(a=>a.periodInMinutes)"
                        ),
                        90,
                    )
                    await settings.close()
                    page = context.pages[0]
                    await page.goto("https://unrelated.test/ordinary?private=1")
                    await page.wait_for_timeout(1200)
                    messages = await worker.evaluate("self.messages")
                    self.assertEqual(
                        [r["title"] for r in messages[0]["cards"]], ["Visible"]
                    )
                    attempts = await worker.evaluate("self.nativeAttempts")
                    self.assertEqual(
                        attempts[:2], [messages[0]["capture_id"]] * 2
                    )
                    self.assertRegex(
                        messages[0]["capture_id"], r"^[0-9a-f-]{36}$"
                    )
                    self.assertEqual(messages[0]["source"], "viewed")
                    self.assertEqual(
                        messages[0]["page"], "https://unrelated.test"
                    )
                    self.assertEqual(
                        messages[0]["cards"][0]["match"], "advertiser_domain"
                    )
                    self.assertNotIn("screenshot", messages[0]["cards"][0])
                    self.assertGreater(
                        messages[0]["cards"][0]["layout"]["card_width"], 0
                    )
                    self.assertEqual(await page.evaluate("scrollY"), 0)
                    await context.route(
                        "https://mail.ru/",
                        lambda route: route.fulfill(
                            content_type="text/html", body=MAIL_HTML
                        ),
                    )
                    await page.goto("https://mail.ru/")
                    expected = await collect_ads(
                        page, wait_seconds=0, visible_only=True
                    )
                    self.assertEqual(len(expected), 2)
                    for _ in range(25):
                        messages = await worker.evaluate("self.messages")
                        if len(messages) == 2:
                            break
                        await page.wait_for_timeout(200)
                    self.assertEqual(messages[1]["page"], "https://mail.ru")
                    self.assertEqual(
                        messages[1]["cards"],
                        [
                            dict(expected[0], match="advertiser_domain"),
                            dict(expected[1], match="advertiser"),
                        ],
                    )
                    result = await worker.evaluate("""() => {
                        self.blockedTabOperations = [];
                        for (const method of ["create", "update", "reload", "remove"]) {
                            const operation = chrome.tabs[method].bind(chrome.tabs);
                            chrome.tabs[method] = async (...args) => {
                                if (!self.blockedTabOperations.includes(method)) {
                                    self.blockedTabOperations.push(method);
                                    throw new Error("Tabs cannot be edited right now (user may be dragging a tab).");
                                }
                                return operation(...args);
                            };
                        }
                        return start();
                    }""")
                    self.assertTrue(result["ok"], result)
                    for _ in range(135):
                        await page.wait_for_timeout(1000)
                        messages = await worker.evaluate("self.messages")
                        if len(messages) == 5 and len(context.pages) == 1:
                            break
                    state = await worker.evaluate("""async () => ({
                        job: await job(), tabs: (await chrome.tabs.query({})).map(t => [t.id,t.active,t.url])
                    })""")
                    self.assertEqual(len(messages), 5, state)
                    self.assertEqual(
                        [x["page"] for x in messages[2:]],
                        [
                            "https://www.gismeteo.ru",
                            "https://second.test",
                            "https://empty.test",
                        ],
                    )
                    self.assertEqual(messages[2]["source"], "scheduled")
                    self.assertEqual(
                        [r["title"] for r in messages[2]["cards"]],
                        ["Visible", "Below"],
                    )
                    self.assertEqual(
                        [r["title"] for r in messages[3]["cards"]],
                        ["Visible", "Below"],
                    )
                    for captured in (messages[2], messages[3]):
                        shots = [r.get("screenshot") for r in captured["cards"]]
                        self.assertTrue(
                            all(shots),
                            (captured["page"], [bool(s) for s in shots]),
                        )
                        metadata = await page.evaluate(
                            """async shots => {
                            return Promise.all(shots.map(async data => {
                                const bitmap = await createImageBitmap(
                                    new Blob([Uint8Array.from(atob(data), c => c.charCodeAt(0))], {type:'image/jpeg'}));
                                const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
                                const ctx = canvas.getContext('2d');
                                ctx.drawImage(bitmap, 0, 0);
                                const pixel = (x,y) => Array.from(ctx.getImageData(x,y,1,1).data).slice(0,3);
                                return [bitmap.width, bitmap.height, pixel(15,15), pixel(bitmap.width - 15,15)];
                            }));
                        }""",
                            shots,
                        )
                        self.assertTrue(
                            all(
                                w == 320 and h in (119, 120)
                                for w, h, *_ in metadata
                            ),
                            metadata,
                        )
                        blue, red, green = (
                            metadata[0][2],
                            metadata[0][3],
                            metadata[1][2],
                        )
                        self.assertGreater(
                            blue[2] - max(blue[:2]), 60
                        )  # Blue card background.
                        self.assertGreater(
                            red[0] - max(red[1:]), 80
                        )  # Red disclosure overlay.
                        self.assertGreater(
                            green[1] - max(green[0], green[2]), 40
                        )  # Card below the fold.
                    self.assertEqual(messages[4]["cards"], [])
                    self.assertEqual(
                        [x["detected"] for x in messages[2:]], [3, 6, 9]
                    )
                    self.assertEqual(list(loads.values()), [1, 2, 3])
                    self.assertEqual(len(context.pages), 1)
                    self.assertCountEqual(
                        await worker.evaluate("self.blockedTabOperations"),
                        ["create", "update", "reload", "remove"],
                    )
                    await worker.evaluate(
                        "chrome.storage.local.set({captureViewed: true})"
                    )
                    await page.goto("https://outside-list.test/")
                    for _ in range(25):
                        messages = await worker.evaluate("self.messages")
                        if len(messages) == 6:
                            break
                        await page.wait_for_timeout(200)
                    self.assertFalse(messages[5]["capture"])
                    self.assertNotIn("screenshot", messages[5]["cards"][0])
                    await page.goto("https://www.gismeteo.ru/")
                    for _ in range(35):
                        messages = await worker.evaluate("self.messages")
                        if any(
                            card.get("screenshot")
                            for entry in messages[6:]
                            for card in entry["cards"]
                        ):
                            break
                        await page.wait_for_timeout(200)
                    captures = [
                        entry
                        for entry in messages[6:]
                        if any(
                            card.get("screenshot") for card in entry["cards"]
                        )
                    ]
                    self.assertEqual(len(captures), 1)
                    self.assertTrue(captures[0]["capture"])
                    self.assertEqual(captures[0]["source"], "viewed")
                    self.assertEqual(
                        [card["title"] for card in captures[0]["cards"]],
                        ["Visible"],
                    )
                    self.assertEqual(await page.evaluate("scrollY"), 0)
                finally:
                    await context.close()
