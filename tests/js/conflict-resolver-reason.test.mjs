// Resolving a conflict can end in a refusal for good. The page then names the
// reason and not the internal status "(dead)" (Refs #3361).
import { beforeAll, describe, expect, it } from "vitest";

let factory;

beforeAll(async () => {
    window.Alpine = {
        data: (name, build) => {
            if (name === "conflictResolver") factory = build;
        },
    };
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/conflict-resolver.js");
    document.dispatchEvent(new Event("alpine:init"));
});

function messageFor(result) {
    const resolver = factory();
    resolver.$el = document.createElement("div");
    Object.assign(resolver.$el.dataset, {
        reasonNotFound: "Deleted on the server",
        reasonInvalid: "Rejected as invalid",
        reasonFieldUnavailable: "A field is gone",
        reasonLegalHold: "Under a legal hold",
        reasonOtherFacility: "Written in another facility",
    });
    resolver.init();
    resolver._markResult(result);
    return resolver.error;
}

describe("a resolved conflict that the server refuses", () => {
    it.each([
        ["not-found", "Deleted on the server"],
        ["invalid", "Rejected as invalid"],
        ["field-unavailable", "A field is gone"],
        ["legal-hold", "Under a legal hold"],
        ["other-facility", "Written in another facility"],
    ])("names the reason %s", (deadReason, text) => {
        expect(messageFor({ status: "dead", deadReason })).toBe(text);
    });

    it("keeps the general message for a passing failure", () => {
        expect(messageFor({ status: "error" })).toContain("(error)");
    });
});
