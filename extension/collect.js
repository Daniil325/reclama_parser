(async () => {
    const send = request => chrome.runtime.sendMessage(request);
    const known = new Set(["media-right", "article-teaser-right", "media-top", "media-middle", "media-bottom"]);
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const key = card => JSON.stringify([card.slot, card.ad_id || card.click_url, card.title, card.image_url, card.advertiser, card.layout.image_width, card.layout.image_height]);

    function logCaptureFailure(source) {
        console.warn(JSON.stringify({
            timestamp: new Date().toISOString(), component: "extension.collect",
            level: "warning", event: "card_capture_failed", source,
        }));
    }

    function roots() {
        const found = [];
        function walk(root, placement, insideClosed) {
            found.push([root, placement, insideClosed]);
            for (const el of root.querySelectorAll("*")) {
                if (el.namespaceURI !== "http://www.w3.org/1999/xhtml") continue;
                const shadow = chrome.dom.openOrClosedShadowRoot(el);
                if (!shadow && el.localName !== "iframe" && el.localName !== "frame") continue;
                let slot = placement;
                for (let n = el; n; n = n.parentElement) {
                    if (known.has(n.id)) { slot = n.id; break; }
                    slot ||= n.getAttribute("data-ad-slot");
                }
                slot ||= el.id;
                if (shadow) {
                    walk(shadow, slot, insideClosed || shadow.mode === "closed");
                }
                // Same-origin frames only. Do not request access to arbitrary third-party sites.
                if (el.contentDocument) {
                    walk(el.contentDocument, slot, insideClosed);
                }
            }
        }
        walk(document, "", false);
        return found;
    }

    async function scan(visibleOnly, targets, detected) {
        const settings = await chrome.storage.local.get(defaults);
        if (!configured(settings) || includesHost(location.hostname, settings.excluded)
            || (visibleOnly && !settings.viewed)) return new Map();
        const rememberTarget = targets && ((card, element) => targets.set(card, element));
        const batches = await Promise.all(roots().map(([root, slot, insideClosed]) =>
            scanAdRoot.call(root, slot, visibleOnly, insideClosed, [], rememberTarget)));
        const found = batches.flat();
        if (detected) {
            for (const card of found) detected.add(key(card));
        }
        const matches = found.filter(card => companyMatch(card, settings));
        return new Map(matches.map(card => [key(card), card]));
    }

    async function captureVisible(current, cards, targets, attempts, visibleOnly) {
        const candidates = [];
        for (const [id, card] of current) {
            if (cards.get(id)?.screenshot || (attempts.get(id) || 0) >= 2) continue;
            const target = targets.get(card);
            const rect = adCaptureRect(target);
            if (!rect) {
                cards.get(id).screenshot_error ||= "card_not_fully_visible";
                continue;
            }
            candidates.push({card, rect, id, target});
            attempts.set(id, (attempts.get(id) || 0) + 1);
            if (candidates.length === 8) break;
        }
        if (!candidates.length) return;
        const result = await send({type: "capture", candidates: candidates.map(({card, rect}) => ({card, rect}))});
        if (!result?.ok || !result.shots.length) {
            for (const {id} of candidates) {
                cards.get(id).screenshot_error = result?.error ? "chrome_capture_failed" : "frame_unavailable";
            }
            return;
        }
        // A carousel or layout can change while Chrome is painting the frame.
        // Keep the frame only if the same DOM card and creative are still there.
        const afterTargets = new Map();
        const after = await scan(visibleOnly, afterTargets);
        const shots = new Map(result.shots.map(({index, data}) => [index, data]));
        for (const [index, {id, card, rect, target}] of candidates.entries()) {
            if (!shots.has(index)) {
                cards.get(id).screenshot_error = "frame_unavailable";
                continue;
            }
            if (afterTargets.get(after.get(id)) === target &&
                JSON.stringify(adCaptureRect(target)) === JSON.stringify(rect)) {
                cards.set(id, {...card, screenshot: shots.get(index)});
            } else {
                cards.get(id).screenshot_error = "card_changed";
            }
        }
    }

    async function scheduled() {
        const cards = new Map();
        const detected = new Set();
        const attempts = new Map();
        for (let i = 0; i < 10; i++) {
            await wait(i ? 1200 : 2500);
            const mode = await send({type: "mode"});
            if (!mode.background) return;
            // Reloading a tab can restore the previous attempt's scroll offset.
            if (i === 0 && (scrollX || scrollY)) {
                scrollTo({left: 0, top: 0, behavior: "instant"});
                await wait(150);
                if (!(await send({type: "mode"})).background) return;
            }
            const targets = mode.capture ? new Map() : null;
            const current = await scan(false, targets, detected);
            for (const [id, card] of current) {
                const prior = cards.get(id);
                if (!prior?.screenshot) cards.set(id, {...prior, ...card});
            }
            if (targets) {
                try {
                    await captureVisible(current, cards, targets, attempts, false);
                } catch {
                    logCaptureFailure("scheduled");
                }
            }
            // Chrome can paint an inactive tab without setting document.hidden.
            if (i < 7 && (await send({type: "mode"})).background) {
                scrollBy({top: innerHeight * 0.8, behavior: "instant"});
            }
        }
        await send({type: "save", background: true, cards: [...cards.values()], detected: detected.size});
    }

    const mode = await send({type: "mode"});
    if (mode.background) {
        await scheduled();
        return;
    }

    // Reading a normal tab must never cause navigation, scrolling or extra impressions.
    const seen = new Set();
    const seenScreenshots = new Set();
    const viewAttempts = new Map();
    let busy = false;
    let previousURL = location.href;
    function clearViewed() {
        seen.clear();
        seenScreenshots.clear();
        viewAttempts.clear();
    }
    chrome.storage.onChanged.addListener((changes, area) => {
        if (area === "local" && (changes.names || changes.domains || changes.captureViewed || changes.sites)) {
            clearViewed();
        }
    });
    async function onView() {
        if (busy || document.hidden || !chrome.runtime.id) return;
        busy = true;
        try {
            if (location.href !== previousURL) {
                previousURL = location.href;
                clearViewed();
            }
            const mode = await send({type: "mode"});
            if (!mode.viewed || mode.background) return;
            const targets = mode.capture ? new Map() : null;
            const current = await scan(true, targets);
            if (targets) {
                const candidates = new Map([...current].filter(([id]) => !seenScreenshots.has(id)));
                try {
                    await captureVisible(candidates, current, targets, viewAttempts, true);
                } catch {
                    logCaptureFailure("viewed");
                }
            }
            const cards = [...current.values()].filter(card => !seen.has(key(card)) ||
                (card.screenshot && !seenScreenshots.has(key(card))));
            if (!cards.length || document.hidden) return;
            const result = await send({type: "save", background: false, cards});
            if (result.ok) {
                let savedScreenshots = result.screenshots || 0;
                for (const card of cards) {
                    const id = key(card);
                    seen.add(id);
                    if (card.screenshot && savedScreenshots > 0) {
                        seenScreenshots.add(id);
                        savedScreenshots--;
                    }
                }
            }
        } finally {
            busy = false;
        }
    }
    document.addEventListener("visibilitychange", onView);
    setInterval(onView, 4000);
    await onView();
})();
