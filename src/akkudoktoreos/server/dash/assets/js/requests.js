// Orders the requests for the page content. htmx orders only the requests of one element, so a late
// answer would replace a page that the user opened after it.
//
// - The answer of a tab, a step, a search or the history shows only if none that the user asked for
//   later shows already. So an older answer still shows if the newer page fails to load.
// - The answer of a control shows only on the page that the control is from. A change is never
//   aborted, as EOSdash may not have it yet.
// - The page content is locked while its change, a tab or a page of the history is on the way, as the
//   answer replaces it. Otherwise htmx would drop a second change, and the user would lose what they
//   type.
// - The menu and the language form are locked, too, while EOSdash saves. So the user sees the answer,
//   e.g. an error, and no page opens that EOS built before the change. Only Back, or a step clicked
//   before, can still replace the page. The new page stays locked until the answer comes. Then it
//   loads again, and a box above all pages shows the message of the answer.
// - If Back fails to load its page, the browser loads the address again.
// - If EOSdash does not confirm a change, e.g. as the connection is lost, the box says so. The form
//   still shows the new value.
(function () {
    const CONTENT = ["page-content", "config-sections"];
    const CONTROLS = ["dashboard-menu", "dashboard-controls"];
    const MESSAGE = "dashboard-message";
    const orders = new WeakMap();  // event of the user -> its place in the order of all events
    const sent = new WeakMap();    // request -> what was known when it was sent
    const locks = new Map();       // request -> what it locks
    let count = 0;
    let shown = 0;         // place of the newest page that shows, or that the address names
    let page = 0;          // changes when another page shows
    let saved = 0;         // place of the last answer to a request that saves
    let restoring = null;  // request of htmx for a page of the history
    let backFailed = false;  // whether the browser has to load the address again
    let reloader = null;   // element that sends the request of reload()

    function orderOf(event) {
        if (!event) return ++count;
        if (!orders.has(event)) orders.set(event, ++count);
        return orders.get(event);
    }
    function describe(elt, verb, event) {
        // It keeps the place of the page that it loads again
        const isReload = elt === reloader;
        return {
            order: isReload ? shown : orderOf(event),
            page: page,
            path: location.pathname,
            isChange: verb !== "get",
            isTab: !!elt.closest("#dashboard-menu"),
            isReload: isReload,
            setsAddress: elt.matches("[hx-push-url], [hx-replace-url]"),
        };
    }
    // Other actions, such as the search for a place, can take long and lose nothing
    function saves({ verb, parameters }) {
        return verb !== "get" && !["cache", "database"].includes(parameters.category)
            && !["search_location", "preview_homeassistant_location", "check_pv_planes"]
                .includes(parameters.action);
    }
    function isOld(request) {
        if (request.isChange) return request.page !== page;
        return request.order < shown || (!request.isTab && request.path !== location.pathname);
    }

    function onConfigPage() {
        return location.pathname.endsWith("/eosdash/configuration");
    }
    function showLock() {
        const active = [...locks.values()];
        const content = document.getElementById("page-content");
        if (content) content.toggleAttribute("inert", active.some((lock) => lock.locksPage()));
        for (const id of CONTROLS) {
            const control = document.getElementById(id);
            if (control) control.toggleAttribute("inert", isSaving());
        }
    }
    // htmx knows the forms of a new page only after this delay. Before that, the browser would send
    // a form itself. htmx starts its delay before the event loadend, so it ends first.
    function afterSettle(xhr, action) {
        xhr.addEventListener("loadend", () => {
            setTimeout(action, htmx.config.defaultSettleDelay);
        });
    }
    function lock(xhr, locksPage, saves = false) {
        locks.set(xhr, { locksPage, saves });
        showLock();
        afterSettle(xhr, () => {
            locks.delete(xhr);
            showLock();
        });
    }
    function showOtherPage() {
        page++;
        setTimeout(showLock);  // after the swap
    }
    // Locked content loses the focus. The ids of the fields are unique only in their form.
    function keepFocus(xhr, field) {
        if (!field || !field.closest("#page-content")) return;
        const nameOf = (item) => JSON.stringify([
            item.id, item.name,
            !item.id && (item.type === "button" || item.type === "submit") ? item.textContent : "",
            item.parentElement.closest("[id]").id,
            item.form && item.form.elements.key && item.form.elements.key.value,
        ]);
        const name = nameOf(field);
        const vals = field.getAttribute("hx-vals");
        const { tagName, selectionStart, selectionEnd } = field;
        const before = page;
        afterSettle(xhr, () => {
            if (page !== before || document.activeElement !== document.body) return;
            let same = field.isConnected ? [field]
                : [...document.querySelectorAll("#page-content " + tagName)]
                    .filter((item) => nameOf(item) === name);
            if (same.length > 1) same = same.filter((item) => item.getAttribute("hx-vals") === vals);
            if (same.length !== 1) return;
            same[0].focus({ preventScroll: true });
            // Only text fields have a selection
            if (typeof selectionStart === "number" && same[0].setSelectionRange) {
                same[0].setSelectionRange(selectionStart, selectionEnd);
            }
        });
    }
    // The pages that htmx saved for Back can show the value before a change
    function forgetSavedPages() {
        try {
            sessionStorage.removeItem("htmx-history-cache");
        } catch (error) {
            // The browser refuses the storage. Then htmx saves no page.
        }
    }

    function stopRestoring() {
        const xhr = restoring;
        restoring = null;
        if (xhr) xhr.abort();
    }
    // Shows a message until the user closes it. It is outside of the body, as Back replaces that.
    function showMessage(content) {
        const old = document.getElementById(MESSAGE);
        if (old) old.remove();
        const template = document.getElementById(MESSAGE + "-template");
        const box = template.content.firstElementChild.cloneNode(true);
        box.id = MESSAGE;
        box.prepend(content);
        box.querySelector("[data-close]").addEventListener("click", () => box.remove());
        document.documentElement.append(box);
    }
    // The Config page also has the errors of older changes. An error names its setting.
    function messageOf(answer, key) {
        const page = new DOMParser().parseFromString(answer, "text/html");
        return [...page.querySelectorAll("[role=alert]")]
            .find(({ textContent }) =>
                !key || textContent.includes(key + " ") || textContent.includes(key + ":"));
    }
    // For a change that failed without a page as its answer. A 403 has a text of its own.
    function failureOf(xhr) {
        const template = document.getElementById(MESSAGE + "-template");
        const alert = template.content.querySelector("[role=alert]").cloneNode(true);
        if (xhr.status === 403) alert.querySelector("pre").textContent = xhr.responseText;
        return alert;
    }
    function isSaving() {
        return [...locks.values()].some((lock) => lock.saves);
    }
    // Another document would not get the answer. The browser asks whether to leave.
    window.addEventListener("beforeunload", (event) => {
        if (isSaving()) event.preventDefault();
    });
    // The message has to survive that the browser loads the page
    function reloadAddress() {
        const box = document.getElementById(MESSAGE);
        try {
            if (box) sessionStorage.setItem(MESSAGE, box.firstElementChild.outerHTML);
        } catch (error) {
            // The browser refuses the storage
        }
        location.reload();
    }
    document.addEventListener("DOMContentLoaded", () => {
        try {
            const message = sessionStorage.getItem(MESSAGE);
            sessionStorage.removeItem(MESSAGE);
            if (message) showMessage(messageOf(message));
        } catch (error) {
            // The browser refuses the storage
        }
    });
    function reload() {
        // That page loads again itself
        if (restoring) return;
        if (backFailed) return reloadAddress();
        const address = new URL(location.href);
        // The start page has no tab of its own. It shows the page of the marked tab.
        const tab = document.querySelector("#dashboard-menu [aria-current]");
        if (tab) address.pathname = new URL(tab.getAttribute("hx-get"), location.href).pathname;
        const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
        address.searchParams.set("dark", dark);
        reloader = document.getElementById("page-content").firstElementChild;
        if (reloader) htmx.ajax("GET", address.href, { source: reloader, target: "#page-content" });
    }
    // A change can answer before a search that the user typed before it. Its answer shows the cards
    // of that search, and the swap drops the search. So the address has to name it.
    function nameSearch() {
        const box = document.getElementById("config-search");
        const address = new URL(location.href);
        if (!box || restoring || !onConfigPage()) return;
        if (box.value === (address.searchParams.get("search") || "")) return;
        address.searchParams.set("search", box.value);
        const path = address.pathname + address.search;
        history.replaceState({ htmx: true }, "", path);
        try {
            sessionStorage.setItem("htmx-current-path-for-history", path);
        } catch (error) {
            // The browser refuses the storage. Then htmx saves no page.
        }
    }

    function beforeSwap(event) {
        const detail = event.detail;
        const request = detail.xhr && sent.get(detail.xhr);
        if (!request || !detail.shouldSwap) return;
        // The event comes again on each parent
        sent.delete(detail.xhr);
        if (isOld(request)) {
            detail.shouldSwap = false;
            // A newer page took the place of the old one. htmx saved that for Back.
            if (request.isReload) forgetSavedPages();
            return;
        }
        // The history can have replaced the content area since the click
        if (!detail.target.isConnected) {
            detail.target = document.getElementById(detail.target.id) || detail.target;
        }
        if (request.isChange) setTimeout(nameSearch);
        if (request.isReload) return;
        shown = Math.max(shown, request.order);
        if (request.isChange) return;
        if (request.setsAddress) stopRestoring();
        if (detail.target.id === "page-content") showOtherPage();
    }

    // The search waits after a key. A click in that time is newer.
    document.addEventListener("keyup", orderOf, true);
    // htmx triggers this also when it sends a queued request
    document.addEventListener("htmx:confirm", (event) => {
        const { elt, verb, target, triggeringEvent } = event.detail;
        if (!CONTENT.includes(target.id)) return;
        const request = describe(elt, verb, triggeringEvent);
        if (!request.isChange && isOld(request)) event.preventDefault();
    });
    document.addEventListener("htmx:beforeSend", (event) => {
        const { xhr, target, requestConfig } = event.detail;
        if (!CONTENT.includes(target.id)) return;
        const { elt, verb, triggeringEvent } = requestConfig;
        const request = describe(elt, verb, triggeringEvent);
        sent.set(xhr, request);
        // On the target, as the event does not reach the document if the target is gone
        target.addEventListener("htmx:beforeSwap", beforeSwap);
        if (request.isTab) lock(xhr, () => request.order > shown);
        if (!request.isChange && !request.isReload) return;
        const focused = document.activeElement;
        const isSave = saves(requestConfig);
        lock(xhr, () => isSave || request.page === page, isSave);
        keepFocus(xhr, focused);
        if (!request.isChange) return;
        xhr.addEventListener("loadend", () => {
            forgetSavedPages();
            if (!isSave) return;
            saved = ++count;
            const hasLeft = request.page !== page || restoring || backFailed;
            const hasFailed = xhr.status < 200 || xhr.status >= 300;
            // EOSdash shows the text of a 403 itself while the page is the same
            if (hasFailed && (hasLeft || xhr.status !== 403)) showMessage(failureOf(xhr));
            if (!hasLeft) return;
            const message = messageOf(xhr.responseText, requestConfig.parameters.key);
            if (message) showMessage(message);
            setTimeout(reload, htmx.config.defaultSettleDelay);
        });
    });
    // The browser changes the address before htmx has the page
    document.addEventListener("htmx:historyCacheMiss", (event) => {
        const xhr = event.detail.xhr;
        stopRestoring();
        restoring = xhr;
        shown = ++count;
        lock(xhr, () => true);
        xhr.addEventListener("loadend", () => {
            // It failed, as htmx:historyRestore did not come
            if (restoring !== xhr) return;
            restoring = null;
            backFailed = true;
            // Otherwise the answer of the change would get lost. reload() follows it.
            if (!isSaving()) reloadAddress();
        });
    });
    document.addEventListener("htmx:historyRestore", (event) => {
        if (event.detail.cacheMiss) {
            restoring = null;
            if (shown < saved) setTimeout(reload);
        } else {
            stopRestoring();
            shown = ++count;
        }
        showOtherPage();
    });
})();
