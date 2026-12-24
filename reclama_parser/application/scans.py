"""One-off browser collection scenarios."""

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from reclama_parser.domain.ads import AdCard

MarkupFormat = Literal["html", "mhtml"]


@dataclass(frozen=True)
class SavePageCommand:
    """Save page markup in the requested format."""

    url: str
    output: Path
    mode: MarkupFormat


@dataclass(frozen=True)
class SavePageCommandHandler:
    """Capture markup and write it to the caller's output file."""

    capture: Callable[[str, MarkupFormat], Awaitable[str]]
    write_text: Callable[[Path, str], object]

    async def __call__(self, command: SavePageCommand) -> None:
        markup = await self.capture(command.url, command.mode)
        self.write_text(command.output, markup)


@dataclass(frozen=True)
class CollectAdsCommand:
    """Collect ads once and write the observed cards to JSON."""

    url: str
    output: Path
    slots: Sequence[str] | None
    wait_seconds: float
    headed: bool
    chrome: bool


@dataclass(frozen=True)
class CollectAdsCommandHandler:
    """Collect a set of cards and return the number written."""

    capture: Callable[[CollectAdsCommand], Awaitable[list[AdCard]]]
    write_text: Callable[[Path, str], object]

    async def __call__(self, command: CollectAdsCommand) -> int:
        cards = await self.capture(command)
        self.write_text(
            command.output,
            json.dumps(cards, ensure_ascii=False, indent=2) + "\n",
        )
        return len(cards)
