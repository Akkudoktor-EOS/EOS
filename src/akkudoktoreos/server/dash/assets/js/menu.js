// Keeps the mark of the open page in the menu. htmx changes the address before it swaps a page in,
// and not for a page that fails to load. A page from the history brings the menu of that time.
(function () {
    let width = 0;
    function markOpenTab() {
        const menu = document.getElementById("dashboard-menu");
        if (!menu) return;
        const tabs = [...menu.querySelectorAll("button[hx-get]")];
        const current = tabs.find((tab) =>
            new URL(tab.getAttribute("hx-get"), location.href).pathname === location.pathname);
        // The start page has no tab of its own. It keeps the mark of the tab that it opens.
        if (current) {
            tabs.forEach((tab) => tab.removeAttribute("aria-current"));
            current.setAttribute("aria-current", "page");
        }
        // On a narrow screen the menu scrolls sideways
        const open = menu.querySelector("[aria-current]");
        width = menu.clientWidth;
        if (open) menu.scrollLeft = open.offsetLeft - (menu.clientWidth - open.offsetWidth) / 2;
    }
    for (const event of [
        "DOMContentLoaded",
        "htmx:pushedIntoHistory",
        "htmx:replacedInHistory",
        "htmx:historyRestore",
    ]) document.addEventListener(event, markOpenTab);
    // A phone that turns. Scrolling on a phone changes only the height. The width of the window does
    // not tell: on a phone it can be the width of the content, the same in both directions.
    window.addEventListener("resize", () => {
        const menu = document.getElementById("dashboard-menu");
        if (menu && menu.clientWidth !== width) markOpenTab();
    });
})();
