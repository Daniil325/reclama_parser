const form = document.querySelector("form");
const run = document.querySelector("#run");
const output = document.querySelector("#last");
const message = document.querySelector("#message");
const send = request => chrome.runtime.sendMessage(request);
const screenshotErrors = {
    card_not_fully_visible: "карточка вне видимой области или перекрыта",
    chrome_capture_failed: "Chrome вернул ошибку захвата",
    frame_unavailable: "Chrome не вернул кадр",
    card_changed: "карточка сменилась во время съёмки",
    capture_budget: "исчерпан лимит снимков",
    invalid_or_unwritable_screenshot: "не удалось сохранить кадр",
};

async function renderStatus() {
    const {job} = await chrome.storage.session.get("job");
    const {last} = await chrome.storage.local.get("last");
    run.textContent = job ? "Остановить обход" : "Обойти сейчас";
    run.dataset.action = job ? "stop" : "start";
    if (job) {
        output.textContent = "Обход · " + (job.total - job.remaining.length) + " из " + job.total;
        if (job.reloads) output.textContent += " · Попытка " + (job.reloads + 1);
    }
    else if (!last) output.textContent = "Ожидание первого сбора";
    else if (!last.ok) output.textContent = "Ошибка: " + last.error;
    else {
        const mode = last.source === "viewed" ? "Просмотр" : "Фон";
        output.textContent = mode + " · " + new Date(last.time).toLocaleString("ru-RU") +
            (last.detected === undefined ? " · Карточек: " + last.count :
                " · Распознано: " + last.detected + " · Совпадений: " + last.count) +
            " · Исходников: " + last.images +
            (last.screenshots === undefined ? "" : " · Снимков: " + last.screenshots) +
            (last.loads > 1 ? " · Загрузок: " + last.loads : "");
        const reasons = (last.screenshot_errors || []).map(code => screenshotErrors[code]).filter(Boolean);
        if (reasons.length) output.textContent += " · Причины пропуска: " + reasons.join(", ");
    }
}

async function save() {
    const data = {type: "settings"};
    for (const key of Object.keys(defaults)) {
        const el = form.elements[key];
        data[key] = el.type === "checkbox" ? el.checked : el.value;
    }
    const result = await send(data);
    message.textContent = result.ok ? "Настройки сохранены" : result.error;
    return result.ok;
}
form.onsubmit = async event => {
    event.preventDefault();
    await save();
};
run.onclick = async () => {
    const type = run.dataset.action;
    if (type === "start" && !(await save())) return;
    const result = await send({type});
    message.textContent = result.ok ? "" : result.error;
    await renderStatus();
};
chrome.storage.onChanged.addListener(renderStatus);
chrome.storage.local.get(defaults).then(settings => {
    for (const [key, value] of Object.entries(settings)) {
        const el = form.elements[key];
        if (typeof value === "boolean") el.checked = value;
        else el.value = Array.isArray(value) ? value.join("\n") : value;
    }
    if (!configured(settings)) message.textContent = "Укажите домен или рекламодателя для начала сбора.";
    renderStatus();
});
