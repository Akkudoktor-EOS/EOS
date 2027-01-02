// Orders the requests for the page content. htmx orders only the requests of one element, so a late
// answer would replace a page that the user opened after it.
//
// - The answer of a tab, a step, a search or the history shows only if none that the user asked for
//   later shows already. So an older answer still shows if the newer page fails to load.
// - The answer of a control shows only on the page that the control is from. A change is never
//   aborted, as EOSdash may not have it yet.
// - The page content is locked while its change, a tab or a page of the history is on the way, as the
//   answer replaces it. Otherwise htmx would drop a second change, and the user would lose what they
//   type. The menu stays free.
// - The Config page loads again if EOS may not have had a change when it was built.
(function () {
    const CONTENT = ["page-content", "config-sections"];
    const orders = new WeakMap();  // event of the user -> its place in the order of all events
    const sent = new WeakMap();    // request -> what was known when it was sent
    const locks = new Map();       // request -> tells whether it locks the page that shows
    let count = 0;
    let shown = 0;         // place of the newest page that shows, or that the address names
    let page = 0;          // changes when another page shows
    let changed = 0;       // place of the last answer to a change of the configuration
    let restoring = null;  // request of htmx for a page of the history
    let shownBefore = 0;   // `shown` before that request
    let reloadLater = false;  // whether reloadConfig() waits for that request
    let reloader = null;   // element that sends the request of reloadConfig()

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
            sentAt: ++count,
            page: page,
            path: location.pathname,
            isChange: verb !== "get",
            isTab: !!elt.closest("#dashboard-menu"),
            isReload: isReload,
            setsAddress: elt.matches("[hx-push-url], [hx-replace-url]"),
        };
    }
    // Not e.g. the database actions of the Admin page, which can take long
    function changesConfig(config) {
        return config.verb !== "get" && (config.parameters.category === "configuration"
            || /\/eosdash\/(configuration|wizard)$/.test(config.path));
    }
    function isOld(request) {
        if (request.isChange) return request.page !== page;
        return request.order < shown || (!request.isTab && request.path !== location.pathname);
    }

    function onConfigPage() {
        return location.pathname.endsWith("/eosdash/configuration");
    }
    function showLock() {
        const content = document.getElementById("page-content");
        if (content) content.toggleAttribute("inert", [...locks.values()].some((on) => on()));
    }
    // htmx knows the forms of a new page only after this delay. Before that, the browser would send
    // a form itself. htmx starts its delay before the event loadend, so it ends first.
    function afterSettle(xhr, action) {
        xhr.addEventListener("loadend", () => {
            setTimeout(action, htmx.config.defaultSettleDelay);
        });
    }
    function lock(xhr, locksThisPage) {
        locks.set(xhr, locksThisPage);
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
            item.id, item.name, item.type === "button" || item.type === "submit" ? item.textContent : "",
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
    function reloadConfig() {
        reloadLater = restoring !== null;
        if (reloadLater || !onConfigPage()) return;
        reloader = document.getElementById("page-content").firstElementChild;
        if (reloader) htmx.ajax("GET", location.href, { source: reloader, target: "#page-content" });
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
            if (request.changesConfig) afterSettle(detail.xhr, reloadConfig);
            return;
        }
        // The history can have replaced the content area since the click
        if (!detail.target.isConnected) {
            detail.target = document.getElementById(detail.target.id) || detail.target;
        }
        // After keepFocus(), so that it can keep the focus again
        if (request.sentAt < changed) afterSettle(detail.xhr, reloadConfig);
        if (request.isChange) setTimeout(nameSearch);
        if (request.isChange || request.isReload) return;
        shown = request.order;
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
        request.changesConfig = changesConfig(requestConfig);
        sent.set(xhr, request);
        // On the target, as the event does not reach the document if the target is gone
        target.addEventListener("htmx:beforeSwap", beforeSwap);
        if (request.isTab) lock(xhr, () => request.order > shown);
        if (!request.isChange && !request.isReload) return;
        const focused = document.activeElement;
        // The Config page waits for every change of the configuration, as reloadConfig() follows it
        lock(xhr, () => request.page === page || (request.changesConfig && onConfigPage()));
        keepFocus(xhr, focused);
        if (!request.isChange) return;
        xhr.addEventListener("loadend", () => {
            if (request.changesConfig) changed = ++count;
            forgetSavedPages();
        });
    });
    // The browser changes the address before htmx has the page
    document.addEventListener("htmx:historyCacheMiss", (event) => {
        const xhr = event.detail.xhr;
        const place = ++count;
        // After a second Back, the page before the first one still shows
        if (!restoring) shownBefore = shown;
        stopRestoring();
        restoring = xhr;
        shown = place;
        lock(xhr, () => true);
        xhr.addEventListener("load", () => {
            if (xhr.status < 400 && place < changed) setTimeout(reloadConfig);
        });
        xhr.addEventListener("loadend", () => {
            // It failed, as htmx:historyRestore did not come
            if (restoring !== xhr) return;
            restoring = null;
            if (shown === place) shown = shownBefore;
            if (reloadLater) setTimeout(reloadConfig);
        });
    });
    document.addEventListener("htmx:historyRestore", (event) => {
        if (event.detail.cacheMiss) {
            restoring = null;
        } else {
            stopRestoring();
            shown = ++count;
        }
        showOtherPage();
    });
})();
