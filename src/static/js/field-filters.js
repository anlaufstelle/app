/** Explicit search clearing for the structured-filter lists. */
(function () {
  "use strict";
  if (document.documentElement.dataset.fieldFiltersReady) return;
  document.documentElement.dataset.fieldFiltersReady = "1";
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
