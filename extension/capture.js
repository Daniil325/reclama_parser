// Coordinates are CSS pixels. Read layout in the same document that supplied the card.
function adCaptureRect(element) {
    if (!element?.isConnected) return null;
    const wrapper = element.closest(".ya-unit-wrapper");
    const card = wrapper?.querySelectorAll("a.yrw-url").length === 1 ? wrapper : element;
    if (card.getClientRects().length !== 1) return null;
    const bounds = card.getBoundingClientRect();
    let left = bounds.left, top = bounds.top;
    const width = bounds.width, height = bounds.height;
    if (width < 32 || height < 18 || width > 1800 || height > 1800) return null;
    let target = card;
    let view = card.ownerDocument.defaultView;
    while (view) {
        const viewport = view.visualViewport;
        if (!viewport || viewport.scale !== 1 || viewport.offsetLeft || viewport.offsetTop) return null;
        if (left < 0 || top < 0 || left + width > viewport.width || top + height > viewport.height) return null;
        if (!adHitTest(target, left, top, width, height)) return null;
        if (view === window) {
            const x = Math.ceil(left + scrollX);
            const y = Math.ceil(top + scrollY);
            return {x, y, width: Math.floor(left + scrollX + width) - x,
                    height: Math.floor(top + scrollY + height) - y};
        }
        // Only same-origin frames without transforms or scaling can be projected safely.
        const frame = view.frameElement;
        if (!frame) return null;
        const outer = frame.getBoundingClientRect();
        if (Math.abs(outer.width - frame.offsetWidth) > 1 || Math.abs(outer.height - frame.offsetHeight) > 1
            || getComputedStyle(frame).transform !== "none") return null;
        left += outer.left + frame.clientLeft;
        top += outer.top + frame.clientTop;
        target = frame;
        view = frame.ownerDocument.defaultView;
    }
    return null;
}

function adHitTest(target, left, top, width, height) {
    // Check inside the card and across its shadow hosts. An unrelated overlay
    // or a clipped parent must not be captured as part of the creative.
    const insetX = Math.min(14, width / 4);
    const insetY = Math.min(14, height / 4);
    const points = [
        [left + width / 2, top + height / 2],
        [left + insetX, top + insetY],
        [left + width - insetX, top + insetY],
        [left + insetX, top + height - insetY],
        [left + width - insetX, top + height - insetY],
    ];
    for (let node = target; node;) {
        if (!node.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
        const root = node.getRootNode();
        for (const [x, y] of points) {
            const hit = root.elementFromPoint(x, y);
            if (!hit || !node.contains(hit)) return false;
        }
        node = root.host;
    }
    return true;
}
