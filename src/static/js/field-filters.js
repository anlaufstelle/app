/** Explicit search clearing for the structured-filter lists. */
(function () {
  "use strict";
  if (document.documentElement.dataset.fieldFiltersReady) return;
  document.documentElement.dataset.fieldFiltersReady = "1";
  document.addEventListener("input", function (event) {
    if (event.isComposing && event.target.matches("[data-filter-ime-safe]")) event.stopPropagation();
  }, true);
  var sentValues = new WeakMap();
  function values(form) {
    var result = {};
    new FormData(form).forEach(function (value, name) {
      if (!result[name]) result[name] = [];
      result[name].push(value);
    });
    return result;
  }
  document.addEventListener("htmx:beforeRequest", function (event) {
    var form = event.detail.elt.closest("#event-filters, #case-filters, #client-filters");
    if (!form && event.detail.target) {
      var forms = { "event-table": "event-filters", "case-table": "case-filters", "client-table": "client-filters" };
      form = document.getElementById(forms[event.detail.target.id]);
    }
    if (form) sentValues.set(form, values(form));
  });
  document.addEventListener("htmx:oobBeforeSwap", function (event) {
    var previous = event.detail.target;
    if (!previous.matches("#event-filters, #case-filters, #client-filters")) return;
    previous.querySelectorAll("details[data-filter-panel-state][id]").forEach(function (panel) {
      var replacement = event.detail.fragment.querySelector("#" + panel.id);
      if (replacement) replacement.open = panel.open;
    });
    var snapshot = sentValues.get(previous);
    if (!snapshot) return;
    var current = values(previous);
    event.detail.fragment.querySelectorAll("input[name], select[name]").forEach(function (control) {
      if (JSON.stringify(current[control.name]) === JSON.stringify(snapshot[control.name])) return;
      var selected = current[control.name] || [];
      if (control.type === "checkbox" || control.type === "radio") {
        control.checked = selected.includes(control.value);
      } else if (control.tagName === "SELECT") {
        if (control.multiple) {
          Array.from(control.options).forEach(function (option) { option.selected = selected.includes(option.value); });
        } else if (Array.from(control.options).some(function (option) { return option.value === selected[0]; })) {
          control.value = selected[0];
        }
      } else {
        control.value = selected[0] || "";
      }
    });
    sentValues.delete(previous);
  });
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-filter-clear]");
    if (!button) return;
    var input = document.getElementById(button.getAttribute("data-filter-clear"));
    if (!input) return;
    input.value = "";
    input.focus();
    input.form.requestSubmit();
  });
})();
