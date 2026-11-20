document.querySelectorAll("[data-quick-template-choices]").forEach((chooser) => {
    const form = chooser.closest("form[data-quick-template-form]") ?? chooser.parentElement.querySelector("form[data-quick-template-form]");
    if (!form || chooser.hasAttribute("data-quick-template-preserve-input")) return;
    const links = chooser.querySelectorAll("[data-quick-template-link]");
    const note = chooser.querySelector("[data-quick-template-new-tab]");
    for (const link of links) link.removeAttribute("target");

    // Keep the current form open once the user has started entering values.
    function keepCurrentForm() {
        for (const link of links) link.target = "_blank";
        note.hidden = false;
        form.removeEventListener("input", keepCurrentForm);
        form.removeEventListener("change", keepCurrentForm);
    }

    form.addEventListener("input", keepCurrentForm);
    form.addEventListener("change", keepCurrentForm);
});
