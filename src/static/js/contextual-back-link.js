(() => {
    "use strict";

    document.addEventListener("click", (event) => {
        const link = event.target instanceof Element && event.target.closest("a[data-contextual-back]");
        const navigation = window.navigation;
        if (!link || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || !navigation?.canGoBack) {
            return;
        }

        const previous = navigation.entries()[navigation.currentEntry.index - 1];
        // Restore the matching page and its scroll position from the browser history.
        if (previous?.url?.split("#", 1)[0] === link.href) {
            event.preventDefault();
            window.history.back();
        }
    });
})();
