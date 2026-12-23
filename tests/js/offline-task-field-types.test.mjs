// Refs #3350: a field of a document type changes its field type while a new
// task is open or waits for its transfer. The table names, for every kind of
// value, the field types that hold it unchanged. Any other value stays in the
// draft under a name of its own, so that the server names it instead of
// confirming a task without it.
import { beforeAll, describe, expect, it } from "vitest";

const TYPE = "11111111-1111-4111-8111-111111111111";
const FIELD_TYPES = [
    "text", "textarea", "link", "number", "date", "time", "boolean", "select", "multi_select", "file",
];
const OPTIONS = [{ value: "a", label: "A" }, { value: "b", label: "B" }];

// [value, type it was entered in, types that hold it unchanged, reason for the others]
const TABLE = [
    ["desk", "text", ["text", "textarea"], "free text is no number, date, address, answer, option or file"],
    ["a", "text", ["text", "textarea"], "a text that reads like an option was never a selection"],
    ["nein", "text", ["text", "textarea"], "a box knows no text, not even a no"],
    ["false", "text", ["text", "textarea"], "the word is input, an unticked box is not"],
    ["true", "text", ["text", "textarea"], "the word would become a tick"],
    ["42", "text", ["text", "textarea", "number"], "a whole number as a number field writes it"],
    ["042", "text", ["text", "textarea"], "a number field drops the leading zero"],
    ["4.0", "text", ["text", "textarea"], "a number field holds whole numbers"],
    ["99999999999999999999", "text", ["text", "textarea"], "beyond the numbers the server stores"],
    ["2026-12-24", "text", ["text", "textarea", "date"], "a calendar date as a date field writes it"],
    ["2026-02-30", "text", ["text", "textarea"], "no such day"],
    ["24.12.2026", "text", ["text", "textarea"], "a date field would rewrite it"],
    ["14:30", "text", ["text", "textarea", "time"], "a time as a time field writes it"],
    ["24:30", "text", ["text", "textarea"], "no such time"],
    ["https://example.org/a", "text", ["text", "textarea", "link"], "a complete address"],
    ["example.org", "text", ["text", "textarea"], "not a complete address"],
    ["one line", "textarea", ["text", "textarea"], "a single line fits both"],
    ["two\nlines", "textarea", ["textarea"], "a text field drops the line break"],
    ["https://example.org/a", "link", ["text", "textarea", "link"], "an address is text as it stands"],
    ["42", "number", ["text", "textarea", "number"], "a number is text as it stands"],
    ["2026-12-24", "date", ["text", "textarea", "date"], "a date is text as it stands"],
    ["14:30", "time", ["text", "textarea", "time"], "a time is text as it stands"],
    [true, "boolean", ["boolean"], "a tick says nothing without its question"],
    ["a", "select", ["select", "multi_select"], "one option, its key means nothing as text"],
    [["a"], "multi_select", ["select", "multi_select"], "exactly one option fits a single selection"],
    [["a", "b"], "multi_select", ["multi_select"], "a single selection drops the second option"],
];

const field = (type, extra = {}) => ({
    slug: "code", name: "Code", field_type: type, options: type.endsWith("select") ? OPTIONS : [], ...extra,
});
const typed = (...fields) => [{ pk: TYPE, name: "Request", fields }];

beforeAll(async () => {
    await import("../../src/static/js/offline-form-fields.js");
});

function form(types) {
    const component = window.offlineFormFields.withWorkItemDetails({
        facility: { workitemDocumentTypes: types, workitemTypeRequired: true },
        unsentWorkItem: true, wiError: "", workItemErrorId: "error",
        wiValues: { title: "Call back", item_type: "task", priority: "normal", due_time: "" },
    });
    component.offer = (...fields) => {
        component.facility = { workitemDocumentTypes: typed(...fields), workitemTypeRequired: true };
        component.syncWorkItemTypes();
    };
    return component;
}

const plain = (value) => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));
const draftOf = (component) => plain(component.workItemDetailData());
// A single option and a selection of one option are sent the same way.
const wire = (value) => [].concat(value).map(String);

// The two ways a changed type reaches a task: with the form open, or after it was stored.
const WAYS = {
    open(value, from) {
        const component = form(typed(field(from)));
        component.openWorkItemDetails();
        component.editFields[0].value = value;
        return component;
    },
    waiting(value, from) {
        const draft = draftOf(WAYS.open(value, from));
        const component = form(typed(field(from)));
        component.reopen = () => component.openWorkItemDetails(draft);
        return component;
    },
};

function change(component, ...fields) {
    if (component.reopen) {
        component.facility = { workitemDocumentTypes: typed(...fields), workitemTypeRequired: true };
        component.reopen();
        component.reopen = null;
    } else component.offer(...fields);
}

const cases = Object.keys(WAYS).flatMap((way) => TABLE.map(([value, from, holds, reason]) => [way, value, from, holds, reason]));

describe("a value whose field changed its type", () => {
    it.each(cases)("%s: %j from %s fits only %j (%s)", (way, value, from, holds) => {
        const held = [];
        for (const to of FIELD_TYPES) {
            const component = WAYS[way](value, from);
            change(component, field(to));
            const sent = draftOf(component);
            const entries = Object.entries(sent).filter(([name, entry]) => name.startsWith("code") && entry !== "" && entry.length !== 0);
            // Nothing is dropped, changed or doubled, whatever the new type is.
            expect(entries.map(([, entry]) => wire(entry)), to).toEqual([wire(value)]);
            const isHeld = entries[0][0] === "code";
            expect(component.showKeptDetails, to).toBe(!isHeld);
            if (isHeld) {
                expect(wire(component.editFields[0].value), to).toEqual(wire(value));
                held.push(to);
            } else if (to !== "file") {
                expect(component.editFields[0].value, to).toEqual({ boolean: false, multi_select: [] }[to] ?? "");
            }
        }
        expect(held).toEqual(holds);
    });

    it.each(cases)("%s: %j from %s returns with its type", (way, value, from) => {
        for (const to of FIELD_TYPES) {
            const component = WAYS[way](value, from);
            change(component, field(to));
            component.offer(field(from));
            expect(wire(component.editFields[0].value), to).toEqual(wire(value));
            expect(component.showKeptDetails, to).toBe(false);
            expect(wire(draftOf(component).code), to).toEqual(wire(value));
        }
    });

    it("keeps the encryption of a field out of the decision", () => {
        const component = WAYS.open("desk", "text");
        component.offer(field("text", { is_encrypted: true }));
        expect(component.editFields[0].value).toBe("desk");
        component.offer(field("boolean", { is_encrypted: true }));
        expect(draftOf(component).code__previous).toBe("desk");
    });

    it("returns the first value after input in the field of the other type", () => {
        const component = WAYS.open("desk", "text");
        component.offer(field("boolean"));
        component.editFields[0].value = true;
        const draft = draftOf(component);
        expect(draft).toMatchObject({
            code: true, code__previous: "desk", _field_types: ["code:boolean", "code__previous:text"],
        });
        for (const reopened of [component, form(typed(field("boolean")))]) {
            if (reopened !== component) reopened.openWorkItemDetails(draft);
            reopened.offer(field("text"));
            expect(reopened.editFields[0].value).toBe("desk");
            // The tick has no field now; it is sent as well, never dropped.
            expect(draftOf(reopened).code__previous).toBe(true);
            expect(reopened.showKeptDetails).toBe(true);
        }
    });

    it("keeps several values of one field apart", () => {
        const component = WAYS.open("desk", "text");
        component.offer(field("number"));
        component.editFields[0].value = "7";
        component.offer(field("boolean"));
        const draft = draftOf(component);
        expect(draft).toMatchObject({ code__previous: "desk", code__previous1: "7" });
        const reopened = form(typed(field("number")));
        reopened.openWorkItemDetails(draft);
        expect(reopened.editFields[0].value).toBe("7");
        expect(draftOf(reopened)).toMatchObject({ code: "7", code__previous: "desk" });
        expect(draftOf(reopened)).not.toHaveProperty("code__previous1");
    });

    it("sends the value under the plain name once the field is gone", () => {
        const component = WAYS.open("desk", "text");
        component.offer(field("boolean"));
        component.offer();
        expect(draftOf(component)).toMatchObject({ code: "desk" });
        expect(draftOf(component)).not.toHaveProperty("code__previous");
    });

    it("keeps the name of a field apart from the task's own field", () => {
        const component = form(typed(field("text", { slug: "priority" })));
        component.openWorkItemDetails();
        component.editFields[0].value = "own";
        component.offer(field("boolean", { slug: "priority" }));
        const draft = draftOf(component);
        expect(draft).toMatchObject({ priority: "normal", detail_priority__previous: "own" });
        const reopened = form(typed(field("text", { slug: "priority" })));
        reopened.openWorkItemDetails(draft);
        expect(reopened.editFields[0].value).toBe("own");
    });

    it("reads a field named like a built-in property", () => {
        const component = form(typed(field("text", { slug: "constructor" })));
        component.openWorkItemDetails({ title: "Call back" });
        expect(component.editFields[0].value).toBe("");
        component.editFields[0].value = "desk";
        component.offer(field("file", { slug: "constructor" }));
        expect(component.showKeptDetails).toBe(true);
        expect(draftOf(component).constructor__previous).toBe("desk");
    });
});

describe("a box that is not ticked", () => {
    it.each(Object.keys(WAYS))("%s: is no input for a field of another type", (way) => {
        for (const to of FIELD_TYPES) {
            const component = WAYS[way](false, "boolean");
            change(component, field(to));
            expect(component.showKeptDetails, to).toBe(false);
            const draft = draftOf(component);
            expect(["", undefined].includes(draft.code) || draft.code.length === 0, to).toBe(true);
            expect(draft, to).not.toHaveProperty("code__previous");
        }
    });

    it("takes back the tick of the earlier draft", () => {
        const component = form(typed(field("boolean")));
        component.openWorkItemDetails({ title: "Call back", code: true, _field_types: ["code:boolean"] });
        component.editFields[0].value = false;
        const data = component.workItemDetailData();
        expect(Object.hasOwn(data, "code") && data.code === undefined).toBe(true);
    });
});

describe("a selection whose option is no longer offered", () => {
    const only = (type, ...values) => field(type, { options: OPTIONS.filter(({ value }) => values.includes(value)) });
    const selections = Object.keys(WAYS).flatMap((way) => [
        // [value, from, to, still selected, kept]
        ["a", "select", "select", "", "a"],
        ["a", "select", "multi_select", [], "a"],
        [["a", "b"], "multi_select", "multi_select", ["b"], ["a"]],
        [["a"], "multi_select", "multi_select", [], ["a"]],
        [["a", "b"], "multi_select", "select", "", ["a", "b"]],
    ].map((row) => [way, ...row]));

    it.each(selections)("%s: %j in %s, now %s: selected %j, kept %j", (way, value, from, to, selected, kept) => {
        const component = WAYS[way](value, from);
        change(component, only(to, "b"));
        expect(plain(component.editFields[0].value)).toEqual(selected);
        expect(component.editFields[0].options.map((option) => option.value)).toEqual(["b"]);
        expect(component.showKeptDetails).toBe(true);
        expect(draftOf(component).code__previous).toEqual(kept);

        component.offer(field(from));
        expect([].concat(plain(component.editFields[0].value)).sort()).toEqual([].concat(value));
        expect(component.showKeptDetails).toBe(false);
    });
});

describe("a deliberate change of the document type", () => {
    const OTHER = { pk: "22222222-2222-4222-8222-222222222222", name: "Follow-up", fields: [] };
    const choose = (component, pk) => {
        component.workitemDocumentType = pk;
        component.onWorkitemTypeChange();
    };

    it.each(["open", "waiting"])("%s: leaves the other type's value behind after a mere rename of its field", (way) => {
        const component = WAYS[way]("desk", "text");
        const offer = (label) => {
            component.facility = { workitemDocumentTypes: [...typed(field("text", { name: label })), OTHER], workitemTypeRequired: true };
        };
        offer("Code");
        if (component.reopen) component.reopen();
        component.workitemDocumentType = TYPE;
        offer("New label");
        component.syncWorkItemTypes();
        choose(component, OTHER.pk);
        expect(component.showKeptDetails).toBe(false);
        expect(draftOf(component)).not.toHaveProperty("code");
        choose(component, TYPE);
        expect(component.editFields[0].value).toBe("desk");
    });

    it("still sends a value that had lost its field before", () => {
        const component = WAYS.open("desk", "text");
        component.offer(field("boolean"));
        component.facility = { workitemDocumentTypes: [...typed(field("text")), OTHER], workitemTypeRequired: true };
        component.syncWorkItemTypes();
        expect(component.editFields[0].value).toBe("desk");
        choose(component, OTHER.pk);
        expect(component.showKeptDetails).toBe(true);
        expect(draftOf(component).code).toBe("desk");
    });
});

describe("a draft from before the types were recorded", () => {
    it.each([
        [true, "boolean", true], ["on", "boolean", true], ["desk", "text", "desk"], ["42", "number", "42"],
        ["2026-12-24", "date", "2026-12-24"], ["14:30:15", "time", "14:30:15"], ["a", "select", "a"],
        ["a", "multi_select", ["a"]], [["a", "b"], "multi_select", ["a", "b"]], ["two\nlines", "textarea", "two\nlines"],
        ["https://example.org/a", "link", "https://example.org/a"],
    ])("shows %j in its %s field", (value, type, shown) => {
        const component = form(typed(field(type)));
        component.openWorkItemDetails({ title: "Call back", document_type: TYPE, code: value });
        expect(plain(component.editFields[0].value)).toEqual(shown);
        expect(component.showKeptDetails).toBe(false);
    });

    it.each([[true, "text"], [["a"], "text"], ["desk", "boolean"], ["desk", "select"], ["desk", "file"], ["two\nlines", "text"]])(
        "keeps %j beside a %s field", (value, type) => {
            const component = form(typed(field(type)));
            component.openWorkItemDetails({ title: "Call back", document_type: TYPE, code: value });
            expect(component.showKeptDetails).toBe(true);
            expect(plain(draftOf(component).code__previous)).toEqual(value);
        },
    );
});
