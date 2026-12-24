import unittest
from unittest.mock import patch

from playwright.async_api import Error, async_playwright

from reclama_parser.infrastructure import ad_scanner
from reclama_parser.infrastructure.ad_scanner import collect_ads, scan_page

MAIL_HTML = """<!doctype html><meta charset="utf-8">
  <article><a href="/news"><img src="/news.jpg">Новость</a><span>Реклама</span></article>
  <div id="trg-b-123-456"><div id="trg-b-123-4562" data-rendertype="native">
    <div class="multiformat--item--h trg-visibility-check" data-trg-id="789">
      <a data-custclickarea="all" href="https://r.mail.ru/redir/hash">
        <div class="multiformat--img--a" style="background-image:url(/copy.jpg)"></div>
        <img src="/main.jpg" width="300" height="200">
        <div class="multiformat--title--b">Первый</div>
        <div class="multiformat--text--c">Описание</div>
        <div class="multiformat--domain--d">shop.example.org</div>
        <span class="multiformat--adsText--e">Реклама</span>
      </a>
      <a href="https://ads.vk.com/"><img src="/logo.svg"></a>
      <button><img src="/close.svg"></button>
    </div>
  </div></div>
  <div id="trg-b-234-456-02"><div id="b987_456">
    <div layout="type33" view="row">
      <div style="display:none">Реклама закроется через</div>
      <img src="/main.jpg" width="300" height="90"><img src="/blur.jpg" width="360" height="108">
      <div><div>Второй</div><div>Описание</div></div><div>Подробнее</div>
      <div><img class="_mk_vkAdIconImg" src="/icon.svg"><div>Реклама</div>
        <div class="_mk_ageRestrictions">12+</div><div><div>Наша марка</div></div>
      </div>
    </div>
  </div></div>
"""


class AdTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        browser = await playwright.chromium.launch()
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(
            viewport={"width": 1000, "height": 700}
        )

    async def load(self, html, frames=None):
        # No requests leave the browser. Different sites exercise process isolation.
        pages = {"https://weather.test/": html, **(frames or {})}

        async def route(request):
            await request.fulfill(
                content_type="text/html; charset=utf-8",
                body=pages.get(request.request.url, ""),
            )

        await self.page.route("**/*", route)
        await self.page.goto("https://weather.test/")

    async def load_closed(self, html, frames=None):
        await self.load(
            f'<div id="media-middle"><template shadowrootmode="closed">{html}</template></div>',
            frames,
        )

    async def test_exclude_light_and_open_dom(self):
        await self.load("""
            <div id="media-right">
                <a class="feed-item" href="https://code.directadvert.ru/rtb/click/?c=123">Тизер</a>
                <a href="https://yandex.ru/an/count/123" rel="sponsored">Реклама</a>
                <div data-name="adWrapper"><h3>Обычный DOM</h3></div>
                <div><template shadowrootmode="open">
                    <div data-name="adWrapper"><h3>Открытый корень</h3></div>
                </template></div>
            </div>
        """)
        self.assertEqual(await collect_ads(self.page, wait_seconds=0), [])
        self.assertEqual(await collect_ads(self.page, ["media-right"], 0), [])

    async def test_mail_templates_across_roots(self):
        for mode in ("light", "closed", "open"):
            with self.subTest(mode=mode):
                html = (
                    MAIL_HTML
                    if mode == "light"
                    else (
                        f'<div><template shadowrootmode="{mode}">{MAIL_HTML[MAIL_HTML.index("<div id=") :]}</template></div>'
                    )
                )
                await self.load(html)
                cards = await collect_ads(self.page, wait_seconds=0)
                self.assertEqual(
                    [
                        (
                            b["slot"],
                            b["ad_id"],
                            b["title"],
                            b["advertiser"],
                            b["click_url"],
                        )
                        for b in cards
                    ],
                    [
                        (
                            "trg-b-123",
                            "789",
                            "Первый",
                            "shop.example.org",
                            "https://r.mail.ru/redir/hash",
                        ),
                        ("trg-b-234", "987", "Второй", "Наша марка", None),
                    ],
                )
                self.assertEqual(
                    {b["image_url"] for b in cards},
                    {"https://weather.test/main.jpg"},
                )
                self.assertEqual(
                    [b["layout"]["image_width"] for b in cards], [300, 300]
                )
                self.assertEqual(
                    await collect_ads(self.page, ["trg-b-234"], 0), cards[1:]
                )
                self.assertEqual(await collect_ads(self.page, ["other"], 0), [])

    async def test_yandex_classes_in_regular_frame(self):
        await self.load(
            '<iframe src="/ads"></iframe>',
            {
                "https://weather.test/ads": """
            <div class="ya-unit-wrapper" data-ad-slot="right"><div>
              <a class="yrw-url" href="https://yandex.ru/an/count/123">
                <div class="ya-unit-image" style="background-image:url(/image.webp)"></div>
                <span class="ya-unit-title">Акция</span>
                <span class="ya-unit-domain">example.org</span>
              </a>
              <a class="yrw-url" href="/news">
                <span class="ya-unit-title">Новость</span>
                <span class="ya-unit-domain">example.org</span>
              </a>
            </div></div>"""
            },
        )
        cards = await collect_ads(self.page, wait_seconds=0)
        self.assertEqual(
            [
                (b["slot"], b["title"], b["advertiser"], b["image_url"])
                for b in cards
            ],
            [
                (
                    "right",
                    "Акция",
                    "example.org",
                    "https://weather.test/image.webp",
                )
            ],
        )

    async def test_unknown_host_nested_in_open_root(self):
        await self.load("""
            <div><template shadowrootmode="open">
                <div id="new-slot"><template shadowrootmode="closed">
                    <a href="https://yandex.ru/an/count/123">Объявление</a>
                </template></div>
            </template></div>
        """)
        cards = await collect_ads(self.page, wait_seconds=0)
        self.assertEqual(
            [(b["slot"], b["title"]) for b in cards],
            [("new-slot", "Объявление")],
        )
        self.assertEqual(await collect_ads(self.page, ["media-right"], 0), [])

    async def test_shadow_and_mixed_formats(self):
        await self.load("""
            <div id="media-right"></div>
            <script>
                const root = document.querySelector("div").attachShadow({mode:"closed"});
                root.innerHTML = `
                    <div aria-label="Предыдущее объявление"></div>
                    <button>Следующее объявление</button>
                    <div data-name="adWrapper" data-ad-id="123">
                       <a href="/offer" data-asset-click="title">Товар</a>
                       <span data-asset-click="domain">shop.test</span>
                       <img src="pic.jpg" data-name="adaptiveImage">
                    </div>
                    <div class="ya-unit-wrapper">
                        <a class="yrw-url" href="/two"><span data-block-name="title">Второй</span></a>
                    </div>
                    <a href="/third"><img alt="Третий" src="/three.jpg"></a>`;
            </script>
        """)
        cards = await collect_ads(self.page, wait_seconds=0)
        self.assertEqual({b["slot"] for b in cards}, {"media-right"})
        self.assertEqual(
            {b["title"] for b in cards}, {"Товар", "Второй", "Третий"}
        )
        self.assertEqual(cards[0]["advertiser"], "shop.test")
        self.assertEqual(cards[0]["ad_id"], "123")

    async def test_frames_and_explicit_scope(self):
        await self.load(
            """
            <div id="custom"><template shadowrootmode="closed"><iframe src="/frame"></iframe></template></div>
            <iframe src="https://other.test/"></iframe>
        """,
            {
                "https://weather.test/frame": '<iframe src="https://creative.test/dir/page"></iframe>',
                "https://creative.test/dir/page": '<a href="buy"><img src="pic.jpg"></a>',
                "https://other.test/": '<a href="/news"><img src="/news.jpg"></a><a rel="sponsored" href="/ad">Партнёр</a>',
            },
        )
        cards = await collect_ads(self.page, ["custom"], 0)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["slot"], "custom")
        self.assertEqual(
            cards[0]["image_url"], "https://creative.test/dir/pic.jpg"
        )
        self.assertEqual(cards[0]["click_url"], "https://creative.test/dir/buy")
        cards = await collect_ads(self.page, wait_seconds=0)
        self.assertEqual([b["slot"] for b in cards], ["custom"])

    async def test_labels_and_media(self):
        await self.load_closed("""
            <style>.picture {background-image: url('/creative.webp')}</style>
            <article><span>Реклама</span><h3 class="ad-title">Акция</h3><a href="/sale"><div class="picture"></div></a></article>
            <a href="/discount?erid=abc">Скидка</a>
            <div class="ad-slot"><video poster="/clip.jpg"></video></div>
            <div id="yandex_rtb_R-A-123"><a href="/ya">Текст</a></div>
            <a href="https://yandex.ru/an/count/123">Яндекс</a>
            <a rel="sponsored nofollow" href="javascript:void(0)">Пусто</a>
            <div class="header"><a href="/regular">Обычная ссылка</a></div>
        """)
        cards = await collect_ads(self.page, wait_seconds=0)
        self.assertCountEqual(
            [b["title"] for b in cards],
            ["Акция", "Скидка", None, "Текст", "Яндекс"],
        )
        self.assertEqual(
            {b["image_url"] for b in cards if b["image_url"]},
            {
                "https://weather.test/creative.webp",
                "https://weather.test/clip.jpg",
            },
        )

    async def test_scroll_and_updates(self):
        await self.load("""
            <div style="height:1100px"></div>
            <div id="bottom"></div>
            <script>
              window.addEventListener("scroll", () => {
                const el = document.getElementById("bottom").attachShadow({mode: "closed"});
                el.innerHTML = '<a rel="sponsored" href="/lazy">Поздний<img src="/preview.jpg"></a>';
                setTimeout(() => el.querySelector("img").src = "/lazy.jpg", 150);
              }, {once: true});
            </script>
        """)
        cards = await collect_ads(self.page, wait_seconds=1.3)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["image_url"], "https://weather.test/lazy.jpg")

    async def test_same_destination_and_unlinked_creatives(self):
        await self.load_closed(
            """
            <style>.wall {background-image: url('/wall.webp')}</style>
            <div class="ad-slot">
                <a href="/sale">Первый</a><a href="/sale">Второй</a>
            </div>
            <div class="wall" data-ad-slot="wallpaper"></div>
            <div class="sponsored"><h2>Партнёрский проект</h2></div>
            <div class="ad-slot"><img width="1" height="1" src="/pixel"></div>
            <iframe title="Advertisement" src="/embedded"></iframe>
        """,
            {
                "https://weather.test/embedded": '<img alt="Баннер" src="/banner.jpg">'
            },
        )
        cards = await collect_ads(self.page, wait_seconds=0)
        self.assertCountEqual(
            [b["title"] for b in cards],
            ["Первый", "Второй", None, "Партнёрский проект", "Баннер"],
        )
        self.assertEqual(
            {b["image_url"] for b in cards if b["image_url"]},
            {
                "https://weather.test/wall.webp",
                "https://weather.test/banner.jpg",
            },
        )

    async def test_replaced_node(self):
        await self.load_closed('<a href="/sale" rel="sponsored">Акция</a>')
        attempts = 0

        async def transient_error(*args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise Error(
                    "Protocol error (DOM.resolveNode): Node with given id does not belong to the document"
                )
            return await scan_page(*args)

        with patch.object(ad_scanner, "scan_page", side_effect=transient_error):
            cards = await collect_ads(self.page, wait_seconds=0)
        self.assertEqual([b["title"] for b in cards], ["Акция"])

    async def test_visible_snapshot_preserves_position(self):
        await self.load_closed("""
            <div style="width: 200px; height: 100px; overflow: hidden">
                <a rel="sponsored" href="/seen" style="display:block;height:100px">Виден</a>
                <a rel="sponsored" href="/slide">За границей карусели</a>
            </div>
            <a rel="sponsored" style="display:none" href="/hidden">Скрыт</a>
            <a rel="sponsored" style="opacity:0" href="/transparent">Прозрачный</a>
            <div style="height:1500px"></div>
            <a rel="sponsored" href="/below">Ниже окна</a>
        """)
        cards = await collect_ads(
            self.page, ["media-middle"], 0, visible_only=True
        )
        self.assertEqual([c["title"] for c in cards], ["Виден"])
        self.assertEqual(await self.page.evaluate("scrollY"), 0)
        self.assertEqual(len(await collect_ads(self.page, wait_seconds=0)), 5)
