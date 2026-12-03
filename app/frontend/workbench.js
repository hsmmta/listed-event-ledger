"use strict";
const main = document.querySelector("main");
const views = Array.from(main.children).filter(el =>
    el.id || el.matches('a[href="#review"]'));
const menu = Array.from(document.querySelectorAll("aside nav a"));

function route() {
    const target = document.getElementById(location.hash.slice(1)) || document.getElementById("home");
    const panel = views.find(el => el.contains(target)) || document.getElementById("home");
    const inQueue = ["queue", "review", "amount-tasks"].includes(panel.id);
    for (const view of views) {
        const queuePanel = ["queue", "review", "amount-tasks"].includes(view.id);
        view.hidden = view !== panel && !(inQueue && queuePanel);
    }
    const selected = menu.find(link => link.hash === "#" + panel.id) ||
        menu.find(link => link.hash === (inQueue ? "#queue" : "#home"));
    for (const link of menu) {
        if (link === selected) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
    }
    document.getElementById("breadcrumb").textContent =
        panel.id.startsWith("matter-") ? "事项详情" : selected.lastChild.textContent;
    if (["imports", "briefs"].includes(panel.id)) {
        const details = panel.querySelector("details");
        if (details) details.open = true;
    }
    for (let node = target; node && node !== main; node = node.parentElement) {
        if (node.tagName === "DETAILS") node.open = true;
    }
    if ((panel === target && !inQueue) || !location.hash || target.id === "queue") window.scrollTo(0, 0);
    else target.scrollIntoView({block:"start"});
}

const search = document.getElementById("search");
const filters = Array.from(document.querySelectorAll(".filters button"));
let kind = "全部";
function filterItems() {
    const term = search.value.trim().toLocaleLowerCase();
    let count = 0;
    for (const item of document.querySelectorAll("#items .item")) {
        item.hidden = (kind !== "全部" && item.dataset.kind !== kind) ||
            !item.textContent.toLocaleLowerCase().includes(term);
        if (!item.hidden) count++;
    }
    document.getElementById("empty").hidden = count > 0;
}
search.addEventListener("input", filterItems);
for (const button of filters) {
    button.addEventListener("click", () => {
        kind = button.textContent;
        for (const option of filters) option.setAttribute("aria-pressed", String(option === button));
        filterItems();
    });
}
window.addEventListener("hashchange", route);
route();

const askForm = document.getElementById("ask-form");
if (askForm) {
    const fields = askForm.elements;
    const result = document.getElementById("ask-result");
    const submit = askForm.querySelector('[type="submit"]');
    let revision = 0;
    let previousIntent = "";
    function invalidate() {
        revision++;
        result.replaceChildren();
        submit.disabled = false;
    }
    function projects() {
        const options = document.getElementById("project-options").content.querySelectorAll("option");
        document.getElementById("projects").replaceChildren(
            ...Array.from(options).filter(o => o.dataset.company === fields.company.value).map(o => o.cloneNode())
        );
    }
    askForm.addEventListener("input", event => {
        invalidate();
        if (event.target === fields.company) {
            fields.query.value = "";
            projects();
        }
    });
    for (const link of document.querySelectorAll("[data-ask-company]")) {
        link.addEventListener("click", () => {
            invalidate();
            fields.company.value = link.dataset.askCompany;
            projects();
            fields.query.value = link.dataset.askQuery;
            fields.until.value = link.dataset.askUntil.replace(" ", "T");
        });
    }
    result.addEventListener("click", event => {
        const choice = event.target.closest("[data-choice]");
        if (choice) {
            fields.query.value = choice.dataset.choice;
            askForm.requestSubmit();
        }
    });
    askForm.addEventListener("submit", async event => {
        event.preventDefault();
        const request = ++revision;
        const data = new URLSearchParams(new FormData(askForm));
        data.set("previous_intent", previousIntent);
        result.textContent = "正在核对当前时点的材料…";
        submit.disabled = true;
        try {
            const response = await fetch("/ask", {method:"POST", body:data});
            const html = await response.text();
            if (revision !== request) return;
            if (response.ok || response.status === 400) {
                result.innerHTML = html;
                const answer = result.querySelector("[data-intent]");
                if (answer) previousIntent = answer.dataset.intent;
            } else {
                result.textContent = "查询未完成，请刷新页面后重试。";
            }
        } catch {
            if (revision === request) result.textContent = "无法连接本机工作台。";
        } finally {
            if (revision === request) submit.disabled = false;
        }
    });
}

const replayQuery = new URLSearchParams(location.search);
for (const key of ["clock", "batch", "side"]) {
    if (!replayQuery.has(key)) continue;
    for (const link of document.querySelectorAll('a[href^="/brief?"]')) {
        const url = new URL(link.href);
        url.searchParams.set(key, replayQuery.get(key));
        link.href = url.href;
    }
    for (const form of document.querySelectorAll('#ask-form,form[action="/brief"]')) {
        const field = document.createElement("input");
        field.type = "hidden";
        field.name = key;
        field.value = replayQuery.get(key);
        form.append(field);
    }
}
if (askForm && (replayQuery.get("askCompany") || replayQuery.get("askQuery"))) {
    askForm.elements.company.value = replayQuery.get("askCompany") || "";
    askForm.elements.company.dispatchEvent(new Event("input",{bubbles:true}));
    askForm.elements.query.value = replayQuery.get("askQuery") || "";
    askForm.elements.question.value = replayQuery.get("question") || "";
}
