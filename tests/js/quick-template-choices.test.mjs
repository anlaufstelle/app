import { expect, it, vi } from "vitest";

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

// Refs #2843: only a template opened in a further tab tells that tab to keep
// the autosaved draft of the form it came from.
it("marks template links of an autosaved form with keep_draft only for a further tab", async () => {
    vi.resetModules();
    document.body.innerHTML = `
        <form data-quick-template-form data-autosave id="fresh-event">
            <section data-quick-template-choices>
                <a data-quick-template-link target="_blank" href="/events/new/?template=3&keep_draft=1">Event template</a>
                <p data-quick-template-new-tab hidden></p>
            </section>
            <input name="event-details">
        </form>
        <form data-quick-template-form data-autosave data-autosave-keep-draft id="kept-event">
            <section data-quick-template-choices>
                <a data-quick-template-link target="_blank" href="/events/new/?template=4&keep_draft=1">Event template</a>
                <p data-quick-template-new-tab hidden></p>
            </section>
            <input name="event-details">
        </form>
        <div>
            <section data-quick-template-choices id="case-chooser">
                <a data-quick-template-link target="_blank" href="/cases/new/?template=5">Case template</a>
                <p data-quick-template-new-tab hidden></p>
            </section>
            <form data-quick-template-form><input name="title"></form>
        </div>
    `;
    await import("../../src/static/js/quick-template-choices.js");
    const fresh = document.querySelector("#fresh-event a");
    const kept = document.querySelector("#kept-event a");
    const caseLink = document.querySelector("#case-chooser a");

    expect(new URL(fresh.href).searchParams.has("keep_draft")).toBe(false);
    expect(new URL(kept.href).searchParams.get("keep_draft")).toBe("1");
    expect(new URL(caseLink.href).searchParams.has("keep_draft")).toBe(false);
    document.querySelector('#fresh-event [name="event-details"]').dispatchEvent(new Event("input", { bubbles: true }));
    expect(fresh.target).toBe("_blank");
    expect(new URL(fresh.href).searchParams.get("keep_draft")).toBe("1");
    document.querySelector('#case-chooser + form [name="title"]').dispatchEvent(new Event("input", { bubbles: true }));
    expect(new URL(caseLink.href).searchParams.has("keep_draft")).toBe(false);
});
