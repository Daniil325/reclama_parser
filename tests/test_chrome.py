import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from playwright.async_api import Error

from reclama_parser.infrastructure.browser import connect_chrome, live_ads
from reclama_parser.presentation.parser_cli import retry_debugging

URL = "https://www.gismeteo.ru/"


def connection(*pages):
    context = SimpleNamespace(pages=pages)
    return SimpleNamespace(
        connect_over_cdp=AsyncMock(
            return_value=SimpleNamespace(contexts=[context])
        )
    )


class LiveChromeTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_requested_page(self):
        other = SimpleNamespace(url="https://www.gismeteo.ru.example.org/")
        tab = SimpleNamespace(url=URL, evaluate=AsyncMock(return_value=True))
        chrome = connection(other, tab)
        with patch(
            "reclama_parser.infrastructure.browser.collect_ads",
            new_callable=AsyncMock,
            return_value=[{}],
        ) as collect:
            self.assertEqual(await live_ads(chrome, URL, None, 0), [{}])
        chrome.connect_over_cdp.assert_awaited_once_with(
            "chrome", no_defaults=True, timeout=60000
        )
        collect.assert_awaited_once_with(tab, None, 0, visible_only=True)

    async def test_no_fallback_to_unrelated_tab(self):
        with self.assertRaisesRegex(RuntimeError, "нет открытой вкладки"):
            await live_ads(
                connection(SimpleNamespace(url=URL + "news/")), URL, None, 0
            )

    async def test_hidden_and_duplicate_tabs(self):
        tab = SimpleNamespace(url=URL, evaluate=AsyncMock(return_value=False))
        with self.assertRaisesRegex(RuntimeError, "скрыта"):
            await live_ads(connection(tab), URL, None, 0)
        with self.assertRaisesRegex(RuntimeError, "несколько вкладок"):
            await live_ads(connection(tab, tab), URL, None, 0)

    async def test_navigation_cancels_snapshot(self):
        tab = SimpleNamespace(url=URL, evaluate=AsyncMock(return_value=True))

        async def navigate(*args, **kwargs):
            tab.url = URL + "news/"
            return []

        with patch(
            "reclama_parser.infrastructure.browser.collect_ads",
            side_effect=navigate,
        ):
            with self.assertRaisesRegex(RuntimeError, "изменился"):
                await live_ads(connection(tab), URL, None, 0)


class ChromeConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_after_enabling_debugging(self):
        chrome = connection()
        browser = object()
        chrome.connect_over_cdp.side_effect = [
            Error("connect ECONNREFUSED"),
            browser,
        ]
        with (
            patch(
                "reclama_parser.presentation.parser_cli.sys.stdin.isatty",
                return_value=True,
            ),
            patch("builtins.input", return_value=""),
        ):
            self.assertIs(
                await connect_chrome(chrome, retry_debugging), browser
            )
        self.assertEqual(chrome.connect_over_cdp.await_count, 2)

    async def test_non_interactive_never_blocks(self):
        chrome = connection()
        chrome.connect_over_cdp.side_effect = Error(
            "DevToolsActivePort file not found"
        )
        with (
            patch(
                "reclama_parser.presentation.parser_cli.sys.stdin.isatty",
                return_value=False,
            ),
            patch("builtins.input") as prompt,
        ):
            with self.assertRaisesRegex(
                RuntimeError, "chrome://inspect/#remote-debugging"
            ):
                await connect_chrome(chrome, retry_debugging)
        prompt.assert_not_called()
        chrome.connect_over_cdp.assert_awaited_once()

    async def test_no_retry_after_permission_denied(self):
        chrome = connection()
        chrome.connect_over_cdp.side_effect = Error("Connection rejected")
        with (
            patch(
                "reclama_parser.presentation.parser_cli.sys.stdin.isatty",
                return_value=True,
            ),
            patch("builtins.input") as prompt,
        ):
            with self.assertRaisesRegex(RuntimeError, "Chrome не установил"):
                await connect_chrome(chrome, retry_debugging)
        prompt.assert_not_called()
        chrome.connect_over_cdp.assert_awaited_once()
