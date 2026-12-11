/* Unfold has no body-attribute block. Install the shared configuration before the deferred consumers. */
(function () {
    "use strict";
    var config = document.getElementById("admin-quick-exit-config");
    if (!config) return;
    Object.keys(config.dataset).forEach(function (name) {
        document.body.dataset[name] = config.dataset[name];
    });
})();
