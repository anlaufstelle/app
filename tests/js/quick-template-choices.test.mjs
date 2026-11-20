import { expect, it } from "vitest";

it("keeps a form with entered values open when another template is selected", async () => {
    document.body.innerHTML = `
        <div>
            <section data-quick-template-choices id="fresh-chooser">
                <a data-quick-template-link target="_blank" href="?template=2">Neue Vorlage</a>
                <p data-quick-template-new-tab hidden></p>
            </section>
            <form data-quick-template-form><input name="title"></form>
        </div>
        <div>
            <section data-quick-template-choices data-quick-template-preserve-input id="submitted-chooser">
                <a data-quick-template-link target="_blank" href="?template=2">Neue Vorlage</a>
                <p data-quick-template-new-tab></p>
            </section>
            <form data-quick-template-form><input name="title" value="Vorhandene Eingabe"></form>
        </div>
        <form data-quick-template-form>
            <section data-quick-template-choices id="event-chooser">
                <a data-quick-template-link target="_blank" href="?template=3">Ereignisvorlage</a>
                <p data-quick-template-new-tab hidden></p>
            </section>
            <input name="event-details">
        </form>
    `;
    const link = document.querySelector("#fresh-chooser a");
    const note = document.querySelector("#fresh-chooser p");
    await import("../../src/static/js/quick-template-choices.js");

    expect(link.hasAttribute("target")).toBe(false);
    expect(note.hidden).toBe(true);
    document.querySelector("input").dispatchEvent(new Event("input", { bubbles: true }));
    expect(link.target).toBe("_blank");
    expect(note.hidden).toBe(false);
    expect(document.querySelector("#submitted-chooser a").target).toBe("_blank");
    expect(document.querySelector("#submitted-chooser p").hidden).toBe(false);
    const eventLink = document.querySelector("#event-chooser a");
    expect(eventLink.hasAttribute("target")).toBe(false);
    document.querySelector('[name="event-details"]').dispatchEvent(new Event("change", { bubbles: true }));
    expect(eventLink.target).toBe("_blank");
});
