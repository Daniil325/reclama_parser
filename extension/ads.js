async function scanAdRoot(slot, visibleOnly, insideClosed, slots = [], onCard) {
    // Shared by Chrome's content script and CDP. Keep all helpers self-contained.
    const root = this;
    const base = root.baseURI;
    const banners = [];
    const targets = [];
    const regions = new Set();
    const captured = new Set();
    const cardSelector = '[data-name="adWrapper"], .ya-unit-wrapper a.yrw-url, [data-ad-id]';
    const label = /^(?:реклама[.]?|на правах рекламы|партн[её]рский материал|sponsored(?: content)?|advertisement|ad|erid\s*[:=]\s*[\w-]+)$/iu;
    const adName = /(?:^|[\s_-])(?:ads?|advert|advertising|advertisement|adslot|adunit|adsbygoogle|sponsored|reklama|реклама|ya-partner|yandex_rtb|google_ads_iframe|div-gpt-ad|adfox)(?:$|[\s_-])/iu;
    const clean = value => value?.replace(/\s+/gu, " ").trim() || null;
    const text = el => clean(el?.textContent);
    const first = (el, selector) => el.matches(selector) ? el : el.querySelector(selector);
    const httpUrl = value => {
        if (typeof value !== "string" || !value.trim() || value.trim().startsWith("#")) return null;
        try {
            const url = new URL(value, base);
            return /^https?:$/u.test(url.protocol) ? url.href : null;
        } catch {
            return null;
        }
    };

    function adUrl(value) {
        const href = httpUrl(value);
        if (!href) return false;
        const {hostname, pathname, searchParams} = new URL(href);
        return Boolean(searchParams.get("erid"))
            || /(^|\.)(?:doubleclick\.net|googleadservices\.com|googlesyndication\.com|adfox\.ru|ad\.mail\.ru)$/iu.test(hostname)
            || (/(^|\.)yandex\.(?:ru|com|by|kz)$/iu.test(hostname) && /^\/(?:an\/count|adsystem)\//u.test(pathname))
            || (hostname === "yabs.yandex.ru" && pathname.startsWith("/count/"));
    }

    // Keep a disclosure local to its card. Never promote the page or a whole
    // news list just because one of its descendants contains "Реклама".
    function disclosureOwner(el) {
        const link = el.closest("a[href]");
        if (link) return label.test(text(link)) && !link.querySelector("img, video") ? null : link;
        for (let box = el.parentElement, i = 0; box && i < 3; box = box.parentElement, i++) {
            if (box.matches("body, html, main, nav, footer, header, ul, ol")) break;
            if (box.querySelector("a[href], img, video, iframe, h1, h2, h3, [data-src]")) {
                return box.querySelectorAll("a[href]").length <= 1 ? box : null;
            }
        }
        return null;
    }

    function decoration(el) {
        return el.closest('button, ._mk_vkAdIconImg, [class*="svgLogoLink"], [class*="--label--"], a[href^="https://ads.vk.com/"]')
            || (el.matches("img") && ((el.width && el.width <= 16) || (el.height && el.height <= 16)));
    }

    function creative(card, vk) {
        const preferred = vk
            ? [...card.querySelectorAll("img, video[poster]")].find(el => !decoration(el))
            : first(card, '[data-name="adaptiveImage"], [data-block-name="image"], [data-asset-click="image"], .ya-unit-image');
        for (const box of [preferred, card]) {
            if (!box) continue;
            const elements = [box, ...box.querySelectorAll("img, video, [data-src], [data-original], [style], [class]")];
            for (const el of elements) {
                if (el.matches("[data-favicon], iframe, script, source") || (vk && decoration(el))) continue;
                if (el.matches("img") && (el.width === 1 || el.height === 1)) continue;
                const src = httpUrl(el.poster) || httpUrl(el.currentSrc)
                    || httpUrl(el.getAttribute("data-src")) || httpUrl(el.getAttribute("data-original"))
                    || httpUrl(el.getAttribute("src"));
                if (src) return [src, el];
                const bg = getComputedStyle(el).backgroundImage.match(/url\(["']?(.*?)["']?\)/u);
                if (bg && httpUrl(bg[1])) return [httpUrl(bg[1]), el];
            }
        }
        return [null, null];
    }

    function emit(card, link, placement, vk = null) {
        const title = vk ? vk.title : first(card, '[data-asset-click="title"], [data-block-name="title"], .ya-unit-title, .ad-title, h1, h2, h3, h4');
        const advertiser = vk ? vk.advertiser : first(card, '[data-asset-click="domain"], [data-block-name="domain"], .ya-unit-domain, .advertiser, .ad-domain');
        const [image_url, image] = creative(card, vk);
        const click_url = httpUrl(link?.getAttribute("href") || card.getAttribute("data-click-url"));
        const caption = text(title) || clean(image?.getAttribute("alt")) || (!vk && text(link))
            || (!vk && !link && !card.querySelector("script, style") && text(card))
            || ((link || image_url || click_url) && (clean(card.getAttribute("aria-label")) || clean(card.getAttribute("title"))))
            || null;
        const banner = {
            slot: placement || slot || "auto",
            ad_id: vk?.id || card.getAttribute("data-ad-id"),
            title: label.test(caption) ? null : caption,
            advertiser: text(advertiser) || card.getAttribute("data-advertiser")
                || link?.closest("[data-advertiser]")?.getAttribute("data-advertiser") || null,
            image_url, click_url,
        };
        if (banner.title || image_url || (click_url && !label.test(caption))) {
            const box = card.getBoundingClientRect();
            const img = image?.getBoundingClientRect();
            banner.layout = {
                card_width: Math.round(box.width), card_height: Math.round(box.height),
                image_width: Math.round(img?.width || 0), image_height: Math.round(img?.height || 0),
                viewport_width: innerWidth, viewport_height: innerHeight,
                natural_width: image?.naturalWidth || 0, natural_height: image?.naturalHeight || 0,
                pixel_ratio: devicePixelRatio,
            };
            banners.push(banner);
            onCard?.(banner, card);
            if (visibleOnly) {
                targets.push([card, link, image, title].filter(Boolean));
            }
            captured.add(card);
        }
    }

    // A heading or image can have its own ad-related class inside a card.
    function alreadyCaptured(el) {
        for (let n = el; n; n = n.parentElement) {
            if (captured.has(n)) return true;
        }
        return false;
    }

    // Outside a closed tree require an ad network's card structure. A label,
    // a sponsored link or a linked news photo alone is insufficient.
    function placementFor(card) {
        if (slot && slots.length) return slot;
        let placement;
        for (let el = card; el; el = el.parentElement) {
            const stable = el.id.match(/^trg-b-\d+(?=-|$)/u)?.[0];
            if (slots.length) {
                if (slots.includes(el.id)) return el.id;
                if (stable && slots.includes(stable)) return stable;
            }
            placement ||= stable || el.getAttribute("data-ad-slot");
        }
        return slots.length ? null : placement || slot || "auto";
    }

    // VK / myTarget uses hashed class suffixes. The alternate row template
    // has random class names and a JS click handler instead of an anchor.
    const vkSelector = '[data-trg-id].trg-visibility-check, [data-rendertype="native"] [data-trg-id], [layout^="type"][view]:has(._mk_vkAdIconImg)';
    function vkFields(card) {
        const footer = card.querySelector("._mk_vkAdIconImg")?.parentElement;
        const link = card.querySelector('a[data-custclickarea="all"][href], a[class*="--allInLink--"][href]');
        let title = card.querySelector('[class*="--title"]');
        let advertiser = card.querySelector('[class*="--domain"]');
        let id = card.getAttribute("data-trg-id");
        if (footer) {
            const isContent = el => {
                const value = text(el);
                return value && !label.test(value) && !/^(?:\d{1,2}\+|реклама закроется|подробнее$)/iu.test(value);
            };
            advertiser ||= [...footer.children].find(isContent);
            title ||= [...card.querySelectorAll("div, span, h2, h3")].find(el =>
                !el.childElementCount && !footer.contains(el) && !el.closest("button") && isContent(el));
            for (let el = card; el && !id; el = el.parentElement) {
                id = el.id.match(/^b(\d+)_\d+$/u)?.[1];
            }
        }
        if (!footer && !link && !card.querySelector('[class*="--adsText"]')) return null;
        return {id, title, advertiser, link};
    }

    for (const card of root.querySelectorAll(vkSelector)) {
        const placement = placementFor(card);
        if (!placement || alreadyCaptured(card)) continue;
        const vk = vkFields(card);
        if (vk) emit(card, vk.link, placement, vk);
    }

    for (const card of root.querySelectorAll(cardSelector)) {
        if (alreadyCaptured(card) || card.querySelector(vkSelector)) continue;
        if (insideClosed && card.parentElement?.closest(cardSelector)) continue;
        const placement = placementFor(card);
        if (!placement) continue;
        const link = first(card, 'a[data-asset-click="title"][href]')
            || first(card, 'a[data-asset-click="image"][href]') || first(card, "a[href]");
        if (!insideClosed && (!link || !adUrl(link.href)
            || !card.querySelector('.ya-unit-domain, [data-asset-click="domain"], [data-block-name="domain"]')
            || !card.querySelector('.ya-unit-title, [data-asset-click="title"], [data-block-name="title"]'))) continue;
        emit(card, link, placement);
    }

    if (insideClosed && (!slots.length || slot)) {
        for (const el of root.querySelectorAll("*")) {
            if (el.matches("script, style, noscript, template, meta, link, html, body")) continue;
            const name = [el.id, el.getAttribute("class"), el.getAttribute("name")].join(" ");
            if (el.matches('[data-ad-slot], [data-ad-client], [data-ad-unit], [data-erid], [data-advertisement]')
                || adName.test(name) || label.test(el.getAttribute("aria-label") || "")) {
                regions.add(el);
            }
            if (el.childElementCount || el.firstChild?.nodeType !== 3) continue;
            const note = text(el);
            if (label.test(note) || /(?:^|\s)erid\s*[:=]\s*[\w-]+/iu.test(note)) {
                const owner = disclosureOwner(el);
                if (owner) regions.add(owner);
            }
        }

        // Some closed placements contain several formats side by side.
        for (const link of root.querySelectorAll("a[href]")) {
            if (alreadyCaptured(link) || link.closest(cardSelector) || !httpUrl(link.getAttribute("href"))) continue;
            let region = link;
            while (region && !regions.has(region)) region = region.parentElement;
            if (!region && !adUrl(link.href) && !link.matches('[rel~="sponsored" i]')
                && !first(link, "img, video, [data-src], [style*='background-image']")
                && !first(link, "[data-asset-click], [data-block-name]")) continue;
            const card = region && region.querySelectorAll("a[href]").length === 1 ? region : link;
            emit(card, link);
        }

        if (!root.querySelector(`a[href], iframe, frame, ${cardSelector}`)) {
            for (const media of root.querySelectorAll("img, video, [data-click-url], [style*='background-image']")) {
                regions.add(media);
            }
        }

        // Handle self-contained text, CSS, image and video ads without a link.
        for (const el of regions) {
            if (alreadyCaptured(el) || el.querySelector(vkSelector) || el.closest("a[href]")) continue;
            if (el.matches("iframe, frame, script, style, noscript, button, [role=button]")) continue;
            if (el.querySelector(`a[href], iframe, frame, ${cardSelector}`)) continue;
            emit(el, null);
        }
    }
    if (!visibleOnly || !banners.length) return banners;

    // Let Chrome account for viewport, iframe boundaries and carousel clipping.
    const visible = new Set();
    const pending = new Set(targets.flat());
    await new Promise(resolve => {
        const observer = new IntersectionObserver(entries => {
            for (const {target, intersectionRect: rect} of entries) {
                pending.delete(target);
                if (rect.width > 0 && rect.height > 0
                    && target.checkVisibility({opacityProperty: true, visibilityProperty: true})) {
                    visible.add(target);
                }
            }
            if (!pending.size) finish();
        });
        function finish() {
            observer.disconnect();
            clearTimeout(timer);
            resolve();
        }
        const timer = setTimeout(finish, 1000);
        for (const target of pending) observer.observe(target);
    });
    return banners.filter((_, i) => targets[i].some(el => visible.has(el)));
}
