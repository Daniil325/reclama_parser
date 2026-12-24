importScripts("rules.js");

const COLLECT = "ad-monitor";
const TIMEOUT = "ad-timeout-";
const MAX_RELOADS = 2;
const RETRY_DELAY_MS = 3000;
const TAB_EDIT_DELAYS = [300, 700, 1500, 2500];
const MAX_CAPTURE_LENGTH = 240 * 1024;
const CAPTURE_MESSAGE_BUDGET = 1536 * 1024;
const config = () => chrome.storage.local.get(defaults);
const job = async () => (await chrome.storage.session.get("job")).job;
let queue = Promise.resolve();
function serialized(action) {
    const task = queue.then(action);
    queue = task.catch(() => diagnostic("error", "worker_task_failed"));
    return task;
}

function diagnostic(level, event, fields = {}) {
    const emit = level === "warning" ? console.warn : console.error;
    emit(JSON.stringify({
        timestamp: new Date().toISOString(), component: "extension.worker",
        level, event, ...fields,
    }));
}

async function archiveCapture(message) {
    const captureId = crypto.randomUUID();
    const payload = {...message, capture_id: captureId};
    try {
        return await chrome.runtime.sendNativeMessage("local.reclama_parser", payload);
    } catch {
        diagnostic("warning", "archive_response_lost", {
            capture_id: captureId, source: message.source,
        });
        return await chrome.runtime.sendNativeMessage("local.reclama_parser", payload);
    }
}

function tabEditBlocked(error) {
    return error?.message?.includes("Tabs cannot be edited right now");
}

function errorText(error) {
    return tabEditBlocked(error)
        ? "Chrome временно заблокировал изменение вкладок. Отпусти вкладку и нажми «Обойти сейчас»."
        : error.message;
}

async function retryTabEdit(edit) {
    for (let attempt = 0; ; attempt++) {
        try {
            return await edit();
        } catch (error) {
            const delay = TAB_EDIT_DELAYS[attempt];
            if (!delay || !tabEditBlocked(error)) throw error;
            await new Promise(resolve => setTimeout(resolve, delay));
        }
    }
}

async function status(result) {
    await chrome.storage.local.set({last: {...result, time: Date.now()}});
    await chrome.action.setBadgeText({text: result.ok ? String(result.count) : "!"});
}

async function setup() {
    await chrome.alarms.clear("gismeteo-hourly");
    const settings = await config();
    const alarm = await chrome.alarms.get(COLLECT);
    if (!settings.scheduled || !configured(settings) || !settings.sites.length) {
        await chrome.alarms.clear(COLLECT);
    } else if (alarm?.periodInMinutes !== settings.minutes) {
        await chrome.alarms.create(COLLECT, {periodInMinutes: settings.minutes});
    }
}

// One tab at a time. Session storage survives the service worker going idle.
async function next(sites, total) {
    let failure = {ok: false, error: "Нет доступных адресов для обхода"};
    for (const [index, url] of sites.entries()) {
        if (!httpUrl(url)) continue;
        let tab;
        try {
            tab = await retryTabEdit(() => chrome.tabs.create({url: "about:blank", active: false}));
            const current = {id: tab.id, url, remaining: sites.slice(index + 1), total, reloads: 0};
            await chrome.storage.session.set({job: current});
            await chrome.alarms.create(TIMEOUT + tab.id, {delayInMinutes: 1});
            const opened = await retryTabEdit(async () => {
                const pending = await chrome.tabs.get(tab.id);
                const address = pending.pendingUrl || pending.url;
                if (pending.active || (address && address !== "about:blank")) return false;
                await chrome.tabs.update(tab.id, {url});
                return true;
            });
            if (!opened) throw new Error("Вкладка обхода открыта пользователем или сменила адрес");
            return {ok: true};
        } catch (error) {
            if (tab) {
                await chrome.alarms.clear(TIMEOUT + tab.id);
                await chrome.storage.session.remove("job");
                await closeOwned(tab.id);
            }
            failure = {ok: false, error: errorText(error)};
            await status({...failure, source: "scheduled"});
        }
    }
    return failure;
}

async function closeOwned(id) {
    await retryTabEdit(async () => {
        const tab = await chrome.tabs.get(id).catch(() => null);
        if (tab && !tab.active) await chrome.tabs.remove(id);
    }).catch(() => {});
}

async function finish(id, {keep = false, stop = false} = {}) {
    const current = await job();
    if (!current || current.id !== id) return;
    await chrome.storage.session.remove("job");
    await chrome.alarms.clear(TIMEOUT + id);
    if (!keep) await closeOwned(id);
    if (!stop) await next(current.remaining, current.total);
}

async function start() {
    if (await job()) return {ok: false, error: "Обход уже идёт"};
    const settings = await config();
    if (!configured(settings)) return {ok: false, error: "Добавьте домен или название рекламодателя"};
    if (!settings.sites.length) return {ok: false, error: "Добавьте адреса для обхода"};
    return next(settings.sites, settings.sites.length);
}

async function retryEmpty(current, url, detected) {
    // Let Stop, tab activation and settings changes run during the pause.
    await new Promise(resolve => setTimeout(resolve, RETRY_DELAY_MS));
    return serialized(async () => {
        const latest = await job();
        if (latest?.id !== current.id || latest.reloads !== current.reloads) {
            return {ok: false};
        }
        try {
            await chrome.storage.session.set({job: {...latest, reloads: (latest.reloads ?? 0) + 1, detected}});
            await chrome.alarms.create(TIMEOUT + current.id, {delayInMinutes: 1});
            const reloaded = await retryTabEdit(async () => {
                const tab = await chrome.tabs.get(current.id);
                if (tab.active || tab.pendingUrl || tab.url !== url) return false;
                await chrome.tabs.reload(current.id, {bypassCache: true});
                return true;
            });
            if (!reloaded) {
                await finish(current.id, {keep: true});
                return {ok: false};
            }
            return {ok: true, retrying: true};
        } catch (error) {
            const result = {ok: false, error: errorText(error)};
            await status({...result, source: "scheduled"});
            await finish(current.id);
            return result;
        }
    });
}

chrome.runtime.onInstalled.addListener(setup);
chrome.runtime.onStartup.addListener(setup);
chrome.tabs.onActivated.addListener(({tabId}) => serialized(() => finish(tabId, {keep: true})));
chrome.tabs.onRemoved.addListener(id => serialized(() => finish(id, {keep: true})));
chrome.alarms.onAlarm.addListener(({name}) => serialized(async () => {
    if (name === COLLECT && (await config()).scheduled) await start();
    if (name.startsWith(TIMEOUT)) {
        const id = Number(name.slice(TIMEOUT.length));
        if ((await job())?.id !== id) return;
        await status({ok: false, error: "Страница не ответила за минуту"});
        await finish(id);
    }
}));

async function control(request) {
    if (request.type === "start") return start();
    if (request.type === "stop") {
        await finish((await job())?.id, {stop: true});
    } else if (request.type === "settings") {
        const settings = parseSettings(request);
        await finish((await job())?.id, {stop: true});
        await chrome.storage.local.set(settings);
        await setup();
    }
    return {ok: true};
}

async function ownsCaptureTab(sender, background) {
    const tab = await chrome.tabs.get(sender.tab.id).catch(() => null);
    if (!tab || tab.pendingUrl || tab.url !== sender.url) return false;
    return background ? !tab.active && (await job())?.id === tab.id : tab.active;
}

async function captureCards(candidates, sender, background, settings) {
    if (!Array.isArray(candidates) || candidates.length > 8 || !await ownsCaptureTab(sender, background)) {
        return {ok: false};
    }
    const target = {tabId: sender.tab.id};
    const shots = [];
    try {
        await chrome.debugger.attach(target, "1.3");
    } catch (error) {
        return {ok: false, error: error.message};
    }
    try {
        for (const [index, item] of candidates.entries()) {
            if (!companyMatch(item.card, settings)) continue;
            const {x, y, width, height} = item.rect;
            if (![x, y, width, height].every(Number.isSafeInteger) || width < 30 || height < 16
                || width > 1800 || height > 1800 || x < 0 || y < 0) continue;
            if (!await ownsCaptureTab(sender, background)) return {ok: false};
            const {cssVisualViewport: viewport} = await chrome.debugger.sendCommand(target, "Page.getLayoutMetrics");
            if (!viewport || x < viewport.pageX || y < viewport.pageY ||
                x + width > viewport.pageX + viewport.clientWidth ||
                y + height > viewport.pageY + viewport.clientHeight) continue;
            const scale = Math.min(1, 960 / Math.max(width, height));
            const {data} = await chrome.debugger.sendCommand(target, "Page.captureScreenshot", {
                format: "jpeg", quality: 85, fromSurface: true, captureBeyondViewport: false,
                clip: {x, y, width, height, scale},
            });
            if (data?.length <= MAX_CAPTURE_LENGTH) shots.push({index, data});
        }
        return await ownsCaptureTab(sender, background) ? {ok: true, shots} : {ok: false};
    } catch (error) {
        return {ok: false, error: error.message};
    } finally {
        await chrome.debugger.detach(target).catch(() => {});
    }
}

async function handle(request, sender) {
    if (sender.url === chrome.runtime.getURL("popup.html")) return serialized(() => control(request));
    const page = httpUrl(sender.url);
    if (!page || !sender.tab || sender.tab.incognito || sender.frameId !== 0) return {ok: false};
    const id = sender.tab.id;
    const current = await job();
    const background = current?.id === id && !sender.tab.active;
    const settings = await config();
    const enabled = configured(settings) && !includesHost(page.hostname, settings.excluded);
    const canCapture = enabled && (background || sender.tab.active) &&
        captureAllowed(page, settings, background, current);
    if (request.type === "mode") {
        if (background && !enabled) await serialized(() => finish(id));
        return {background: background && enabled, viewed: settings.viewed && enabled,
                capture: canCapture};
    }
    if (request.type === "capture") {
        return canCapture
            ? captureCards(request.candidates, sender, background, settings) : {ok: false};
    }
    if (request.type !== "save" || !enabled || background !== request.background ||
        (!background && (!settings.viewed || !sender.tab.active))) return {ok: false};
    const cards = request.cards.filter(card => {
        card.match = companyMatch(card, settings);
        return !!card.match;
    });
    const detected = background
        ? (current.detected ?? 0) + (Number.isSafeInteger(request.detected) &&
            request.detected >= cards.length && request.detected <= 100000 ? request.detected : cards.length)
        : undefined;
    if (!cards.length) {
        if (!background) return {ok: true, count: 0};
        if ((current.reloads ?? 0) < MAX_RELOADS) return retryEmpty(current, sender.url, detected);
    }
    const source = background ? "scheduled" : "viewed";
    let result;
    try {
        let budget = CAPTURE_MESSAGE_BUDGET;
        for (const card of cards) {
            if (canCapture && typeof card.screenshot === "string" &&
                (card.screenshot.length > MAX_CAPTURE_LENGTH || card.screenshot.length > budget)) {
                card.screenshot_error = "capture_budget";
            }
            if (!canCapture || typeof card.screenshot !== "string"
                || card.screenshot.length > MAX_CAPTURE_LENGTH || card.screenshot.length > budget) {
                delete card.screenshot;
            } else {
                budget -= card.screenshot.length;
            }
        }
        result = await archiveCapture({
            page: page.origin, source, cards, detected, capture: canCapture,
        });
    } catch (error) {
        diagnostic("error", "archive_request_failed", {source});
        result = {ok: false, error: error.message};
    }
    try {
        await status({...result, source, ...(background ? {loads: (current.reloads ?? 0) + 1} : {})});
    } finally {
        if (background) await serialized(() => finish(id));
    }
    return result;
}

chrome.runtime.onMessage.addListener((request, sender, respond) => {
    handle(request, sender).then(respond, error => respond({ok: false, error: error.message}));
    return true;
});
