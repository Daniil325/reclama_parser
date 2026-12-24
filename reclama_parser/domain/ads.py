"""An advertising card observed on a web page."""

from typing import TypedDict


class AdCard(TypedDict):
    """Text, links and layout captured for one advertising card."""

    slot: str | None
    ad_id: str | None
    title: str | None
    advertiser: str | None
    image_url: str | None
    click_url: str | None
    layout: dict[str, int | float]
