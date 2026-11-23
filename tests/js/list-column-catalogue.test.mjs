import { expect, it } from "vitest";

it("filters text entered before the catalogue script loads", async () => {
    document.body.innerHTML = `
        <section data-column-catalogue>
            <input id="column-search" type="search">
            <button value="search">Suchen</button>
            <p data-catalogue-status data-count-one="%(n)s Angabe verfügbar."></p>
            <div data-catalogue-group>
                <h3>Beratung</h3>
                <div data-catalogue-key="duration"><span data-catalogue-label>Dauer</span></div>
                <div data-catalogue-key="location"><span data-catalogue-label>Ort</span></div>
            </div>
        </section>`;
    document.querySelector("#column-search").value = "Dauer";

    await import("../../src/static/js/list-column-catalogue.js");

    expect(document.querySelector('[data-catalogue-key="duration"]').hidden).toBe(false);
    expect(document.querySelector('[data-catalogue-key="location"]').hidden).toBe(true);
    expect(document.querySelector("[data-catalogue-status]").textContent).toBe("1 Angabe verfügbar.");
});
