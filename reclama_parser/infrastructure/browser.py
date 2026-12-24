"""Playwright adapter for page and advertising collection."""

from collections.abc import Callable, Sequence
from urllib.parse import urlsplit

from playwright.async_api import Browser, BrowserType, Error, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from reclama_parser.application.scans import CollectAdsCommand, MarkupFormat
from reclama_parser.domain.ads import AdCard
from reclama_parser.infrastructure.ad_scanner import collect_ads


async def capture_markup(url: str, mode: MarkupFormat) -> str:
    """Read the requested markup format from a new Chromium page."""
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            page = await browser.new_page()
            await page.goto(url, wait_until="domcontentloaded")
            client = await page.context.new_cdp_session(page)
            if mode == "mhtml":
                snap = await client.send(
                    "Page.captureSnapshot", {"format": "mhtml"}
                )
                return snap["data"]
            doc = await client.send("DOM.getDocument", {"depth": 0})
            snapshot = await client.send(
                "DOM.getOuterHTML",
                {
                    "nodeId": doc["root"]["nodeId"],
                    "includeShadowDOM": True,
                },
            )
            return snapshot["outerHTML"]
        finally:
            await browser.close()


def _page_address(url: str) -> tuple[str, str | None, int | None, str, str]:
    address = urlsplit(url)
    return (
        address.scheme,
        address.hostname,
        address.port,
        address.path or "/",
        address.query,
    )


DEBUG_HELP = (
    "Откройте в Chrome chrome://inspect/#remote-debugging и включите "
    "«Allow remote debugging for this browser instance».\n"
    "Затем переключитесь на вкладку с рекламой. "
    "При запросе Chrome нажмите «Разрешить»."
)


async def connect_chrome(
    chromium: BrowserType, retry: Callable[[str], bool | None] | None = None
) -> Browser:
    """Connect to the user's running Chrome, with one interactive retry."""
    for attempt in range(2):
        try:
            # Preserve Chrome's viewport, focus and download settings.
            return await chromium.connect_over_cdp(
                "chrome", no_defaults=True, timeout=60000
            )
        except PlaywrightTimeoutError as exc:
            raise RuntimeError(
                "Chrome не подтвердил подключение за 60 секунд. "
                "Проверьте окно запроса Chrome."
            ) from exc
        except Error as exc:
            details = str(exc)
            # DevToolsActivePort can outlive a disabled debugging session.
            if "ECONNREFUSED" in details:
                reason = (
                    "Порт отладки Chrome не отвечает. "
                    "Возможно, отладка выключена."
                )
            elif "DevToolsActivePort" in details:
                reason = "Не найден действующий порт отладки Chrome."
            elif "EPERM" in details or "EACCES" in details:
                raise RuntimeError(
                    "Операционная система запретила доступ к локальному Chrome."
                ) from exc
            else:
                # Never repeat a browser permission prompt automatically.
                raise RuntimeError(
                    "Chrome не установил соединение. "
                    "Проверьте, разрешён ли доступ в окне Chrome.\n"
                    + DEBUG_HELP
                ) from exc

            message = f"{reason}\n{DEBUG_HELP}"
            if attempt or retry is None:
                raise RuntimeError(message) from exc
            retry_allowed = retry(message)
            if retry_allowed is None:
                raise RuntimeError(message) from exc
            if not retry_allowed:
                raise RuntimeError("Подключение отменено.") from exc


async def live_ads(
    chromium: BrowserType,
    url: str,
    slots: Sequence[str] | None,
    wait_seconds: float,
    retry: Callable[[str], bool | None] | None = None,
) -> list[AdCard]:
    """Collect visible cards from the matching active Chrome tab."""
    target = _page_address(url)
    if target[0] not in ("https", "http") or not target[1]:
        raise ValueError("Укажите полный адрес открытой вкладки Chrome.")
    browser = await connect_chrome(chromium, retry)
    # The enclosing async_playwright context disconnects without closing Chrome.
    pages = [
        page
        for context in browser.contexts
        for page in context.pages
        if _page_address(page.url) == target
    ]
    if not pages:
        raise RuntimeError("В Chrome нет открытой вкладки с указанным URL.")
    if len(pages) > 1:
        pages = [
            page for page in pages if await page.evaluate("document.hasFocus()")
        ]
        if len(pages) != 1:
            raise RuntimeError(
                "Найдено несколько вкладок с этим URL. "
                "Оставьте одну или выберите нужную."
            )
    page = pages[0]
    if not await page.evaluate("document.visibilityState === 'visible'"):
        raise RuntimeError(
            "Вкладка скрыта. Сделайте её активной и повторите запуск."
        )
    cards = await collect_ads(page, slots, wait_seconds, visible_only=True)
    if _page_address(page.url) != target:
        raise RuntimeError(
            "За время сбора адрес вкладки изменился. Результат не сохранён."
        )
    return cards


async def capture_ads(
    command: CollectAdsCommand, *, retry: Callable[[str], bool | None]
) -> list[AdCard]:
    """Collect advertisements using the browser mode chosen by the caller."""
    async with async_playwright() as p:
        if command.chrome:
            return await live_ads(
                p.chromium,
                command.url,
                command.slots,
                command.wait_seconds,
                retry,
            )
        browser = await p.chromium.launch(headless=not command.headed)
        try:
            page = await browser.new_page(
                viewport={"width": 1440, "height": 1000}, locale="ru-RU"
            )
            await page.goto(command.url, wait_until="domcontentloaded")
            return await collect_ads(page, command.slots, command.wait_seconds)
        finally:
            await browser.close()
