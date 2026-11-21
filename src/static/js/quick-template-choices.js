document.querySelectorAll("[data-quick-template-choices]").forEach((chooser) => {
    const form = chooser.closest("form[data-quick-template-form]") ?? chooser.parentElement.querySelector("form[data-quick-template-form]");
    if (!form || chooser.hasAttribute("data-quick-template-preserve-input")) return;
    const links = chooser.querySelectorAll("[data-quick-template-link]");
    const note = chooser.querySelector("[data-quick-template-new-tab]");

    // A template opened in a further tab must not discard the autosaved draft
    // of this form; keep_draft tells the new tab so. A tab that itself keeps
    // another tab's draft passes that on. Refs #2843.
    function markKeepDraft(link, keep) {
        if (!form.hasAttribute("data-autosave")) return;
        const url = new URL(link.href, window.location.href);
        if (keep || form.hasAttribute("data-autosave-keep-draft")) url.searchParams.set("keep_draft", "1");
        else url.searchParams.delete("keep_draft");
        link.href = url.toString();
    }

    for (const link of links) {
        link.removeAttribute("target");
        markKeepDraft(link, false);
    }

    // Keep the current form open once the user has started entering values.
    function keepCurrentForm() {
        for (const link of links) {
            link.target = "_blank";
            markKeepDraft(link, true);
        }
        note.hidden = false;
        form.removeEventListener("input", keepCurrentForm);
        form.removeEventListener("change", keepCurrentForm);
    }

    form.addEventListener("input", keepCurrentForm);
    form.addEventListener("change", keepCurrentForm);
});
