(function () {
    "use strict";

    const catalogue = document.querySelector("[data-column-catalogue]");
    if (!catalogue) return;

    const input = catalogue.querySelector("#column-search");
    const status = catalogue.querySelector("[data-catalogue-status]");
    const groups = catalogue.querySelectorAll("[data-catalogue-group]");

    function normalize(text) {
        return text.trim().toLowerCase().replaceAll("ß", "ss");
    }

    function filterCatalogue() {
        const typed = input.value.trim();
        const query = normalize(typed);
        let count = 0;
        for (const group of groups) {
            const matchesGroup = normalize(group.querySelector("h3").textContent).includes(query);
            let groupCount = 0;
            for (const row of group.querySelectorAll("[data-catalogue-key]")) {
                const label = row.querySelector("[data-catalogue-label]").textContent;
                row.hidden = !matchesGroup && !normalize(label).includes(query);
                if (!row.hidden) groupCount++;
            }
            group.hidden = groupCount === 0;
            count += groupCount;
        }
        if (count) {
            const format = count === 1 ? status.dataset.countOne : status.dataset.countMany;
            status.textContent = format.replace("%(n)s", count);
        } else {
            status.textContent = typed ? status.dataset.noMatch.replace("%(q)s", () => typed) : status.dataset.empty;
        }
    }

    input.addEventListener("input", (event) => {
        if (!event.isComposing) filterCatalogue();
    });
    input.addEventListener("compositionend", filterCatalogue);
    input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.isComposing) event.preventDefault();
    });
    if (input.value !== input.defaultValue) filterCatalogue();
    catalogue.querySelector("button[value='search']").hidden = true;
}());
