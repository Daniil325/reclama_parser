"""Parse browser collection commands and display their results."""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from playwright.async_api import Error

from reclama_parser.application.scans import CollectAdsCommand, SavePageCommand


def retry_debugging(message: str) -> bool | None:
    """Ask the terminal user before retrying a Chrome connection."""
    if not sys.stdin.isatty():
        return None
    print(message, file=sys.stderr)
    try:
        answer = input(
            "После включения нажмите Enter для повтора или q для выхода: "
        )
    except EOFError:
        return False
    return not answer.strip()


def run_parser(
    save_page: Callable[[SavePageCommand], Awaitable[None]],
    collect_ads: Callable[[CollectAdsCommand], Awaitable[int]],
) -> None:
    """Parse CLI arguments and run the requested collection mode."""
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("out")
    parser.add_argument(
        "mode", nargs="?", choices=("html", "mhtml", "ads"), default="html"
    )
    parser.add_argument(
        "--slot",
        action="append",
        help="Искать только в контейнере с этим ID (можно повторять)",
    )
    parser.add_argument(
        "--wait",
        type=float,
        help="Время наблюдения в секундах (5, с --chrome по умолчанию 0)",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Запустить Chromium с видимым окном",
    )
    parser.add_argument(
        "--chrome",
        action="store_true",
        help="Снять видимую рекламу с открытой вкладки Chrome без перезагрузки",
    )
    args = parser.parse_args()
    if args.chrome and (args.mode != "ads" or args.headed):
        parser.error("--chrome используется только в режиме ads без --headed")
    if args.mode == "ads":
        if args.wait is None:
            args.wait = 0 if args.chrome else 5
        if not 0 <= args.wait < float("inf"):
            parser.error("--wait must be a finite, non-negative number")
        command = CollectAdsCommand(
            args.url,
            Path(args.out),
            args.slot,
            args.wait,
            args.headed,
            args.chrome,
        )
        try:
            count = asyncio.run(collect_ads(command))
        except (RuntimeError, ValueError, Error) as exc:
            parser.exit(1, f"Ошибка: {exc}\n")
        print(f"Найдено рекламных карточек: {count}")
    else:
        asyncio.run(
            save_page(SavePageCommand(args.url, Path(args.out), args.mode))
        )
