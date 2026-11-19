/** Public demo measurement and independent, storage-clearing-safe preferences. */
(function () {
  "use strict";

  const optedOut = () => document.cookie.split("; ").includes("umami_public_optout=1");
  function preference(name, enabled) {
    // Logout and demo reset clear storage and caches. These cookies contain only a choice.
    const secure = location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `${name}=${enabled ? 1 : ""}; Path=/; Max-Age=${enabled ? 31536000 : 0}; SameSite=Lax${secure}`;
  }

  try {
    if (localStorage.getItem("umami.disabled")) {
      preference("umami_public_optout", true);
      if (optedOut()) localStorage.removeItem("umami.disabled");
    }
  } catch (_) { /* The choice may not be available when browser storage is disabled. */ }

  const publicToggle = document.querySelector("[data-demo-public-toggle]");
  if (publicToggle) {
    const reflect = () => publicToggle.setAttribute("aria-pressed", String(optedOut()));
    reflect();
    publicToggle.addEventListener("click", () => {
      preference("umami_public_optout", !optedOut());
      reflect();
    });
  }

  const withdraw = document.querySelector("[data-demo-withdraw]");
  if (withdraw) {
    withdraw.addEventListener("click", () => {
      preference("umami_demo_denied", true);
      try { localStorage.setItem("umami-consent", "denied"); } catch (_) { /* Cookie is sufficient. */ }
      const status = document.querySelector("[data-demo-withdrawn]");
      if (status) status.hidden = false;
    });
  }

  const reconsider = document.querySelector("[data-demo-reconsider]");
  if (reconsider) {
    reconsider.addEventListener("click", () => {
      preference("umami_demo_denied", false);
      try { localStorage.removeItem("umami-consent"); } catch (_) { /* Cookie is sufficient. */ }
    });
  }

  const marker = document.querySelector("[data-demo-analytics]");
  if (!marker) return;
  const { src, site, scenario, role } = marker.dataset;
  marker.remove();
  if (optedOut() || !src || !site) return;

  if (scenario && role) {
    // Send only the confirmed demo selection details to the public collector.
    fetch(new URL("api/send", src), {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-umami-hostname": location.hostname },
      credentials: "omit",
      referrerPolicy: "no-referrer",
      keepalive: true,
      body: JSON.stringify({ type: "event", payload: {
        website: site,
        hostname: location.hostname,
        url: "/demo/",
        title: "Demo",
        name: "demo-gestartet",
        data: { szenario: scenario, rolle: role },
      }}),
    }).catch(() => {});
  } else {
    window.demoPublicAnalytics = (_type, payload) => optedOut() ? null : payload;
    const tracker = document.createElement("script");
    tracker.src = src;
    tracker.dataset.websiteId = site;
    tracker.dataset.beforeSend = "demoPublicAnalytics";
    tracker.dataset.excludeSearch = "true";
    document.head.appendChild(tracker);
  }
})();
