import { expect, it } from "vitest";
import Alpine from "@alpinejs/csp";

it("summarizes restored and changed filters without closing the panel", async () => {
    window.Alpine = Alpine;
    await import("../../src/static/js/alpine/dashboards.js");
    document.dispatchEvent(new Event("alpine:init"));
    document.body.innerHTML = `
        <div x-data="workitemInboxFilters" @change="updateSummary">
            <button :aria-expanded="ariaExpanded" @click="toggle"><span x-text="summary"></span></button>
            <label for="assigned">Zugewiesen an</label>
            <select id="assigned" data-filter-default="mine_team">
                <option value="mine_team">Mir &amp; unzugewiesene</option>
                <option value="" selected>Alle</option>
            </select>
            <label for="priority">Priorität</label>
            <select id="priority"><option value="">Alle</option><option value="urgent">Dringend</option></select>
        </div>`;
    Alpine.initTree(document.body);
    const trigger = document.querySelector("button");
    expect(trigger.textContent).toBe("Zugewiesen an: Alle");
    expect(trigger.getAttribute("aria-expanded")).toBe("false");

    trigger.click();
    const priority = document.querySelector("#priority");
    priority.value = "urgent";
    priority.dispatchEvent(new Event("change", { bubbles: true }));
    await Alpine.nextTick();

    expect(trigger.textContent).toBe("Zugewiesen an: Alle · Priorität: Dringend");
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    Alpine.destroyTree(document.body);
});
