const defaults = {
    viewed: true, scheduled: false, capture: true, captureViewed: false,
    minutes: 60, sites: [],
    domains: [], names: [], excluded: [],
};
function httpUrl(value) {
    try {
        const url = new URL(value);
        return /^https?:$/u.test(url.protocol) && !url.username && !url.password ? url : null;
    } catch { return null; }
}
const normalize = value => value.trim().replace(/\s+/gu, " ").toLowerCase();
const includesHost = (host, domains) => domains.some(d => host === d || host.endsWith("." + d));
const configured = settings => settings.domains.length + settings.names.length > 0;

function parseSettings(input) {
    const lines = value => [...new Set(value.split(/\r?\n/u).map(s => s.trim()).filter(Boolean))];
    function domain(value) {
        const url = httpUrl("https://" + value);
        if (!url || /[\s\\/:@?#*]/u.test(value) || !url.hostname.includes(".")) {
            throw Error("Укажите домен без пути и протокола: " + value);
        }
        return url.hostname.replace(/\.$/u, "");
    }
    const settings = {
        viewed: !!input.viewed, scheduled: !!input.scheduled,
        capture: input.capture === undefined ? defaults.capture : Boolean(input.capture),
        captureViewed: Boolean(input.captureViewed),
        minutes: Number(input.minutes),
        domains: lines(input.domains).map(domain), names: lines(input.names).map(normalize),
        excluded: lines(input.excluded).map(domain),
    };
    settings.sites = [...new Set(lines(input.sites).map(value => {
        const url = httpUrl(value);
        if (!url || includesHost(url.hostname, settings.excluded)) {
            throw Error("Недопустимый или исключённый адрес: " + value);
        }
        return url.href;
    }))];
    if (!Number.isInteger(settings.minutes) || settings.minutes < 1 || settings.minutes > 10080) {
        throw Error("Интервал должен быть от 1 до 10 080 минут.");
    }
    if (settings.scheduled && (!settings.sites.length || !configured(settings))) {
        throw Error("Для расписания нужны сайты и хотя бы один домен или рекламодатель.");
    }
    return settings;
}

function publisher(hostname) {
    return hostname.replace(/^www\./u, "");
}

function captureAllowed(page, settings, background, current) {
    if (background) {
        return settings.capture && publisher(page.hostname) === publisher(new URL(current.url).hostname);
    }
    return settings.viewed && settings.captureViewed && settings.sites.some(site =>
        publisher(new URL(site).hostname) === publisher(page.hostname));
}

// Never infer a company from a keyword in the headline or a redirect parameter.
function companyMatch(card, settings) {
    const name = normalize(card.advertiser || "");
    if (name && settings.names.includes(name)) return "advertiser";
    const displayed = name && !/\s/u.test(name) ? httpUrl(name.includes("://") ? name : "https://" + name) : null;
    for (const [field, url] of [["advertiser_domain", displayed], ["click_domain", httpUrl(card.click_url)]]) {
        if (url && includesHost(url.hostname.replace(/\.$/u, ""), settings.domains)) return field;
    }
    return null;
}
