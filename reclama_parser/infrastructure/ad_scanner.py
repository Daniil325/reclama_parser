import asyncio
from collections.abc import Iterator, Sequence
from time import monotonic
from typing import Any, cast

from playwright.async_api import CDPSession, Error, Page

from reclama_parser.config import PROJECT
from reclama_parser.domain.ads import AdCard

# Known placements remain useful hints, but do not limit automatic discovery.
AD_SLOTS = (
    "media-right",
    "article-teaser-right",
    "media-top",
    "media-middle",
    "media-bottom",
)
PARSE_BANNERS = (PROJECT / "extension" / "ads.js").read_text(encoding="utf-8")
MAX_SCROLLS = 40
STALE_NODE_ERRORS = (
    "No node with given id",
    "Could not find node",
    "does not belong to the document",
    "Execution context was destroyed",
    "Cannot find context",
    "Frame has been detached",
    "Target closed",
)


# Chromium's CDP responses use dynamic protocol dictionaries.
_CDPNode = dict[str, Any]
_FrameScope = tuple[str | None, bool]
_CardIdentity = str | tuple[str | None, str | None] | None
_CardGroups = dict[tuple[str | None, _CardIdentity], list[AdCard]]


def _scan_roots(
    document: _CDPNode,
    slots: Sequence[str],
    context: _FrameScope,
    remote: dict[str, _FrameScope],
) -> Iterator[tuple[_CDPNode, str | None, bool]]:
    """Visit network templates and propagate the frame or shadow scope."""
    pending = [(document, *context)]
    while pending:
        node, slot, closed = pending.pop()
        kind = node.get("shadowRootType")
        if kind == "user-agent":
            continue
        if kind == "closed":
            closed = True
        if kind in ("open", "closed") or node["nodeName"] == "#document":
            yield node, slot, closed

        attrs = node.get("attributes", ())
        attrs = dict(zip(attrs[::2], attrs[1::2]))
        element_id = attrs.get("id")
        if element_id in (slots or AD_SLOTS):
            slot = element_id
        if not slots and not slot:
            slot = attrs.get("data-ad-slot")
            if not slot and (
                node.get("shadowRoots")
                or node["nodeName"] in ("IFRAME", "FRAME")
            ):
                slot = element_id

        # A child document inherits the scope of its frame element.
        if "contentDocument" in node:
            pending.append((node["contentDocument"], slot, closed))
        elif node["nodeName"] in ("IFRAME", "FRAME") and node.get("frameId"):
            remote[node["frameId"]] = (slot, closed)
        for child in node.get("children", ()):
            pending.append((child, slot, closed))
        for shadow in node.get("shadowRoots", ()):
            pending.append((shadow, slot, closed))


async def _parse_root(
    client: CDPSession,
    node: _CDPNode,
    slot: str | None,
    visible_only: bool,
    inside_closed: bool,
    slots: Sequence[str],
) -> list[AdCard]:
    # CDP also resolves closed roots where host.shadowRoot is null.
    resolved = await client.send(
        "DOM.resolveNode",
        {
            "backendNodeId": node["backendNodeId"],
            "objectGroup": "ad-scan",
        },
    )
    result = await client.send(
        "Runtime.callFunctionOn",
        {
            "objectId": resolved["object"]["objectId"],
            "functionDeclaration": PARSE_BANNERS,
            "arguments": [
                {"value": arg}
                for arg in (slot, visible_only, inside_closed, slots)
            ],
            "awaitPromise": True,
            "returnByValue": True,
        },
    )
    if "exceptionDetails" in result:
        details = result["exceptionDetails"]
        raise RuntimeError(
            details.get("exception", {}).get("description", details["text"])
        )
    return cast(list[AdCard], result["result"]["value"])


async def _scan_target(
    client: CDPSession,
    slots: Sequence[str],
    context: _FrameScope,
    remote: dict[str, _FrameScope],
    visible_only: bool = False,
) -> list[AdCard]:
    tree = await client.send("DOM.getDocument", {"depth": -1, "pierce": True})
    banners = []
    try:
        for node, slot, closed in _scan_roots(
            tree["root"], slots, context, remote
        ):
            try:
                banners.extend(
                    await _parse_root(
                        client, node, slot, visible_only, closed, slots
                    )
                )
            except Error as error:
                # A carousel can replace one root while others are still live.
                if not any(msg in str(error) for msg in STALE_NODE_ERRORS):
                    raise
    finally:
        await client.send(
            "Runtime.releaseObjectGroup", {"objectGroup": "ad-scan"}
        )
    return banners


async def scan_page(
    page: Page,
    client: CDPSession,
    slots: Sequence[str],
    visible_only: bool = False,
) -> list[AdCard]:
    """Collect cards from the page and its available cross-process frames."""
    remote: dict[str, _FrameScope] = {}
    banners = await _scan_target(
        client, slots, (None, False), remote, visible_only
    )
    # Chromium runs some cross-site frames in separate processes.
    pending = list(page.main_frame.child_frames)
    for frame in pending:
        if not remote:
            break
        pending.extend(frame.child_frames)
        try:
            child = await page.context.new_cdp_session(frame)
        except Error as error:
            if (
                frame.is_detached()
                or "does not have a separate CDP session" in str(error)
            ):
                continue
            raise
        try:
            info = await child.send("Page.getFrameTree")
            frame_id = info["frameTree"]["frame"]["id"]
            if frame_id in remote:
                banners.extend(
                    await _scan_target(
                        child, slots, remote.pop(frame_id), remote, visible_only
                    )
                )
        finally:
            await child.detach()
    return banners


def _remember(found: _CardGroups, card: AdCard) -> None:
    """Enrich a partial card while keeping distinct ads on the same URL."""
    identity = (
        card["ad_id"] or card["click_url"] or (card["title"], card["image_url"])
    )
    key = (card["slot"], identity)
    group = found.setdefault(key, [])
    for previous in group:
        # A low-resolution placeholder can be replaced by a larger rendition.
        fields = (
            ("title", "advertiser")
            if card["title"] or previous["title"]
            else ("image_url", "advertiser")
        )
        if card["ad_id"] or all(
            not previous[field]
            or not card[field]
            or previous[field] == card[field]
            for field in fields
        ):
            previous.update({k: v for k, v in card.items() if v})
            return
    group.append(card)


async def collect_ads(
    page: Page,
    slots: Sequence[str] | None = None,
    wait_seconds: float = 5,
    *,
    visible_only: bool = False,
) -> list[AdCard]:
    """Collect network cards and creatives in closed shadow trees."""
    slots = list(dict.fromkeys(slots or ()))
    if "" in slots:
        raise ValueError("Slot IDs must not be empty")
    client = await page.context.new_cdp_session(page)
    found: _CardGroups = {}

    async def scan() -> None:
        # Frames and shadow hosts can disappear during a scan.
        for attempt in range(2):
            try:
                cards = await scan_page(page, client, slots, visible_only)
                break
            except Error as error:
                if attempt or not any(
                    msg in str(error) for msg in STALE_NODE_ERRORS
                ):
                    raise
                await asyncio.sleep(0.1)
        for card in cards:
            _remember(found, card)

    try:
        # A live snapshot must never move a user’s viewport, even with --slot.
        for slot in [None] if visible_only else slots or [None]:
            if slot is not None:
                await page.evaluate(
                    """id => document.getElementById(id)?.scrollIntoView({
                    block: 'center', behavior: 'instant'
                })""",
                    slot,
                )
            deadline = monotonic() + wait_seconds
            scrolls = 0
            # Wait for the placement scripts to attach a closed root.
            dwell = (
                min(1.5, wait_seconds / 4)
                if slot is None and not visible_only
                else 0
            )
            next_scroll = monotonic() + dwell
            while True:
                await scan()
                if (
                    dwell
                    and scrolls < MAX_SCROLLS
                    and monotonic() >= next_scroll
                ):
                    moved = await page.evaluate("""() => {
                        const before = scrollY;
                        window.scrollBy({
                            top: innerHeight * 0.8, behavior: 'instant'
                        });
                        return scrollY > before;
                    }""")
                    if moved:
                        scrolls += 1
                        next_scroll = monotonic() + min(0.75, dwell)
                        deadline = max(deadline, next_scroll)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(0.5, remaining))
    finally:
        await client.detach()
    return [card for group in found.values() for card in group]
