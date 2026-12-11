// Refs #2136 (N-2): Mitschauen-/Shoulder-Surfing-Schutz.
//
// Das Modul haengt an drei Dingen, die im Python-Test nicht sichtbar sind: an
// der Reihenfolge (verdecken -> abmelden -> navigieren), an der Form des
// Logout-Beacons (der CSRF-Token muss IM BODY stehen, ein Beacon kann keine
// Header setzen) und an der Fokus-Rueckgabe nach der Sichtblende (WCAG 2.4.3).
// Dazu die Offline-Variante: ohne Server-Konfiguration liest das Modul den
// localStorage-Spiegel, den die Online-Seiten hinterlassen haben.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const LOGOUT_URL = "/logout/";
const DEFAULT_URL = "https://www.wikipedia.org/";
const STORAGE_KEY = "anlaufstelle.quickExit";

// Every write carries an id of its own (Refs #3098); comparisons of stored values ignore it.
function storedValue(key = STORAGE_KEY) {
    const value = JSON.parse(window.localStorage.getItem(key));
    if (value && typeof value === "object") delete value.write;
    return value;
}

// Jede Modul-Instanz verdrahtet Listener an ``window``/``document``. Nach
// ``vi.resetModules()`` bleiben die ALTEN aktiv und wuerden mitfeuern (der
// zweite Test saehe zwei Beacons). Wir merken uns darum, was ein Import
// anhaengt, und raeumen es vor dem naechsten wieder ab. Gewrappt per
// ``Object.defineProperty``, nicht per ``vi.spyOn`` — ein Spy auf
// ``window.addEventListener`` haelt die echten Registrierungen nicht fest.
let _wired = [];

function _install(target, added) {
    const original = target.addEventListener.bind(target);
    Object.defineProperty(target, "addEventListener", {
        configurable: true,
        writable: true,
        value: (type, cb, opts) => {
            added.push([target, type, cb, opts]);
            original(type, cb, opts);
        },
    });
    return () => {
        Object.defineProperty(target, "addEventListener", {
            configurable: true,
            writable: true,
            value: original,
        });
    };
}

function _unwire() {
    _wired.forEach(([target, type, cb, opts]) => target.removeEventListener(type, cb, opts));
    _wired = [];
}

const MARKUP = `
    <a id="skip-link" href="#main-content">Zum Inhalt springen</a>
    <div id="quick-exit-bar">
        <div data-quick-exit-slot hidden>
            <button type="button" id="quick-exit-button">Schnell verlassen</button>
        </div>
    </div>
    <nav id="nav-desktop"><a id="nav-link" href="/clients/">Personen</a></nav>
    <main id="main-content"><input id="feld"><button id="im-inhalt">Speichern</button></main>
    <div id="privacy-screen" hidden role="dialog">
        <div id="privacy-screen-panel">
            <p id="privacy-screen-title">Anlaufstelle</p>
            <button type="button" id="privacy-screen-resume">Fortfahren</button>
        </div>
    </div>
`;

/**
 * Modul frisch laden.
 *
 * @param {object} options
 * @param {object|null} options.dataset ``data-*``-Werte am body; ``null`` =
 *   Offline-Shell (das Template rendert dort keine Konfiguration).
 * @param {boolean} options.beacon ``navigator.sendBeacon`` bereitstellen.
 * @param {boolean} options.beaconOk Rueckgabewert von ``sendBeacon``.
 * @param {boolean} options.inert ``inert`` als unterstuetzt vortaeuschen.
 * @param {boolean} options.keyDropHangs ``clearSessionKey`` loest erst auf,
 *   wenn der Test ``resolveKeyDrop()``/``rejectKeyDrop()`` ruft (bzw. der
 *   Deckel greift).
 * @param {boolean} options.keyDropRejects ``clearSessionKey`` scheitert sofort.
 * @param {boolean} options.keyDropReportsFailure ``clearSessionKey`` meldet
 *   ``{persisted: false}`` (IndexedDB-Delete gescheitert).
 * @param {boolean} options.keyDropSync ``clearSessionKey`` kehrt synchron
 *   zurueck (gibt kein Promise) — nichts nachgewiesen.
 * @param {boolean} options.keyRowRemains Die Rueckleseprobe findet die Zeile
 *   noch.
 */
async function freshLoad({
    dataset = {},
    beacon = true,
    beaconOk = true,
    inert = true,
    keyDropHangs = false,
    keyDropRejects = false,
    keyDropReportsFailure = false,
    keyDropSync = false,
    keyRowRemains = false,
    csrfToken = "TOKEN/42",
    csrfRefresh = null,
    fetchResponse = null,
} = {}) {
    _unwire();
    vi.resetModules();

    document.body.innerHTML = MARKUP;
    Object.keys(document.body.dataset).forEach((key) => delete document.body.dataset[key]);
    if (dataset) {
        Object.entries(dataset).forEach(([key, value]) => {
            document.body.dataset[key] = value;
        });
    }

    if (inert) {
        Object.defineProperty(HTMLElement.prototype, "inert", { configurable: true, writable: true, value: false });
    } else {
        delete HTMLElement.prototype.inert;
    }

    const replace = vi.fn();
    const reload = vi.fn();
    Object.defineProperty(window, "location", {
        configurable: true,
        writable: true,
        value: { href: "http://localhost/clients/", pathname: "/clients/", replace, reload },
    });

    const sendBeacon = vi.fn(() => beaconOk);
    if (beacon) {
        Object.defineProperty(navigator, "sendBeacon", { configurable: true, writable: true, value: sendBeacon });
    } else {
        delete navigator.sendBeacon;
    }

    const fetchSpy = vi.fn(() => Promise.resolve(fetchResponse || { ok: true }));
    window.fetch = fetchSpy;

    // Spiegelt den PRODUKTIONSVERTRAG von crypto.js (Refs #2136/R-L3-13):
    // ``clearSessionKey()`` liefert ``{persisted: true|false}``, und
    // ``hasPersistedSessionKey()`` ist die Rueckleseprobe. Der reale Pfad
    // gegen ein kaputtes IndexedDB steht in
    // ``tests/js/crypto-clear-session-key.test.mjs`` — hier werden die
    // Verzweigungen von quick-exit.js gegen diesen Vertrag durchgespielt.
    let resolveKeyDrop;
    let rejectKeyDrop;
    const keyDropped = new Promise((resolve, reject) => {
        resolveKeyDrop = () => resolve({ persisted: true });
        rejectKeyDrop = reject;
    });
    keyDropped.catch(() => {}); // kein unhandled rejection, wenn der Test nicht awaitet
    const clearSessionKey = vi.fn(() => {
        if (keyDropRejects) return Promise.reject(new Error("IndexedDB kaputt"));
        if (keyDropSync) return { persisted: true }; // gar kein Promise
        if (keyDropReportsFailure) return Promise.resolve({ persisted: false });
        return keyDropHangs ? keyDropped : Promise.resolve({ persisted: true });
    });
    const hasPersistedSessionKey = vi.fn(() => Promise.resolve(keyRowRemains));
    window.crypto_session = { clearSessionKey, hasPersistedSessionKey };

    // Die Fehlerpfade warnen bewusst — abfangen statt die Testausgabe fluten.
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});

    const broadcast = vi.fn();
    window.syncOrchestrator = { broadcast };

    window.getCsrfToken = () => csrfToken;
    window.csrfUtils = csrfRefresh ? { refresh: csrfRefresh } : undefined;

    const added = [];
    const restoreWindow = _install(window, added);
    const restoreDocument = _install(document, added);
    try {
        await import("../../src/static/js/quick-exit.js");
    } finally {
        restoreWindow();
        restoreDocument();
    }
    _wired = added;

    return {
        replace,
        reload,
        sendBeacon,
        fetchSpy,
        clearSessionKey,
        hasPersistedSessionKey,
        broadcast,
        resolveKeyDrop,
        rejectKeyDrop,
        warn,
    };
}

function online(extra = {}) {
    return {
        quickExitUrl: "https://example.org/weather",
        privacyScreen: "0",
        quickExitLogoutUrl: LOGOUT_URL,
        ...extra,
    };
}

function overlay() {
    return document.getElementById("privacy-screen");
}

function press(key, modifiers = {}) {
    window.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...modifiers }));
}

/** Mikrotask-Warteschlange leeren — die Navigation haengt seit R-L3-9 hinter
 *  dem abgewarteten ``clearSessionKey``, ist also nicht mehr synchron. */
async function tick() {
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

beforeEach(() => {
    window.localStorage.clear();
});

afterEach(() => {
    _unwire();
    vi.restoreAllMocks();
    vi.useRealTimers();
    delete window.syncOrchestrator;
    delete window.crypto_session;
});

describe("Konfiguration", () => {
    it("liest die Facility-Werte vom body und spiegelt sie in den localStorage", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });

        const expected = { url: "https://example.org/weather", privacyScreen: true, enabled: true, button: true };
        expect(window.quickExit.config()).toEqual(expected);
        expect(storedValue()).toEqual(expected);
    });

    it("liest offline den Spiegel, weil die Shell keine Konfiguration rendern darf", async () => {
        window.localStorage.setItem(
            STORAGE_KEY,
            JSON.stringify({ url: "https://example.org/weather", privacyScreen: true })
        );

        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toEqual({
            url: "https://example.org/weather",
            privacyScreen: true,
            enabled: true,
            button: true,
        });
    });

    it("faellt ohne Spiegel auf Vorgabeziel und abgeschalteten Sichtschutz zurueck", async () => {
        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toEqual({
            url: DEFAULT_URL,
            privacyScreen: false,
            enabled: true,
            button: true,
        });
    });

    it("verwirft ein Skript-Schema aus dem Spiegel", async () => {
        // Der Serverwert ist validiert, der Spiegel ist es nicht: er liegt im
        // same-origin beschreibbaren localStorage und laeuft direkt in
        // ``location.replace``.
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ url: "javascript:alert(1)", privacyScreen: false }));

        await freshLoad({ dataset: null });

        expect(window.quickExit.config().url).toBe(DEFAULT_URL);
    });
});

describe("Schnell verlassen", () => {
    it("verdeckt den Inhalt, meldet per Beacon ab und navigiert zur Zielseite", async () => {
        const { replace, sendBeacon } = await freshLoad({ dataset: online() });

        document.getElementById("quick-exit-button").click();

        // Verdecken passiert SYNCHRON, noch vor dem Warten auf die
        // Schluessel-Loeschung — das ist der Punkt der Reihenfolge.
        expect(overlay().hidden).toBe(false);
        // Beim Verlassen bleibt die Flaeche leer — "Zum Fortfahren ..." waere
        // dort die falsche Aussage.
        expect(document.getElementById("privacy-screen-panel").hidden).toBe(true);
        expect(document.getElementById("main-content").style.visibility).toBe("hidden");
        expect(sendBeacon).toHaveBeenCalledTimes(1);
        await tick();
        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("schickt den CSRF-Token als Formular-Body, nicht als Header", async () => {
        const { sendBeacon } = await freshLoad({ dataset: online() });

        window.quickExit.trigger();

        const [url, blob] = sendBeacon.mock.calls[0];
        expect(url).toBe(LOGOUT_URL);
        expect(blob.type).toBe("application/x-www-form-urlencoded");
        await expect(blob.text()).resolves.toBe("csrfmiddlewaretoken=TOKEN%2F42");
    });

    it("weicht ohne sendBeacon auf fetch mit keepalive aus", async () => {
        const { fetchSpy, replace } = await freshLoad({ dataset: online(), beacon: false });

        window.quickExit.trigger();

        expect(fetchSpy).toHaveBeenCalledTimes(1);
        const [url, init] = fetchSpy.mock.calls[0];
        expect(url).toBe(LOGOUT_URL);
        expect(init.method).toBe("POST");
        expect(init.keepalive).toBe(true);
        expect(init.headers["X-CSRFToken"]).toBe("TOKEN/42");
        expect(init.body).toBe("csrfmiddlewaretoken=TOKEN%2F42");
        await tick();
        expect(replace).toHaveBeenCalled();
    });

    it("weicht auch aus, wenn sendBeacon die Uebergabe ablehnt", async () => {
        const { fetchSpy, sendBeacon } = await freshLoad({ dataset: online(), beaconOk: false });

        window.quickExit.trigger();

        expect(sendBeacon).toHaveBeenCalledTimes(1);
        expect(fetchSpy).toHaveBeenCalledTimes(1);
    });

    it("navigiert auch dann, wenn der Logout-Versuch wirft", async () => {
        const { replace } = await freshLoad({ dataset: online(), beacon: false });
        window.fetch = () => {
            throw new Error("kein Netz");
        };

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("verwirft offline den Sitzungsschluessel statt abzumelden", async () => {
        // Ohne Server gibt es keinen Logout — die einzige wirksame Sperre ist
        // der lokale Krypto-Schluessel (die Offline-Revocation greift danach).
        const { replace, sendBeacon, clearSessionKey } = await freshLoad({ dataset: null });

        await window.quickExit.trigger();

        expect(sendBeacon).not.toHaveBeenCalled();
        expect(clearSessionKey).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });
});

describe("Schluessel-Loeschung vor der Navigation (R-L3-9)", () => {
    it("navigiert erst, wenn die persistente Loeschung abgeschlossen ist", async () => {
        // Der Kern des HOCH-Befunds: clearSessionKey nullt den RAM-Key
        // synchron, loescht die IndexedDB-Zeile aber asynchron. Reisst
        // location.replace den Kontext vorher weg, bleibt der Schluessel
        // liegen — und die naechste Offline-Shell koennte ihn wieder laden.
        const { replace, resolveKeyDrop, clearSessionKey } = await freshLoad({
            dataset: null,
            keyDropHangs: true,
        });

        const laeuft = window.quickExit.trigger();

        expect(clearSessionKey).toHaveBeenCalledTimes(1);
        // Die Blende liegt bereits — der Bildschirm ist geschuetzt, waehrend
        // gewartet wird.
        expect(overlay().hidden).toBe(false);
        expect(document.getElementById("main-content").style.visibility).toBe("hidden");
        await tick();
        expect(replace).not.toHaveBeenCalled();

        resolveKeyDrop();
        await laeuft;

        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("navigiert nach dem Deckel trotzdem, wenn die Loeschung haengt", async () => {
        vi.useFakeTimers();
        const { replace } = await freshLoad({ dataset: null, keyDropHangs: true });

        const laeuft = window.quickExit.trigger();
        await tick();
        expect(replace).not.toHaveBeenCalled();

        await vi.advanceTimersByTimeAsync(window.quickExit.KEY_DROP_TIMEOUT_MS);
        await laeuft;

        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("navigiert ohne Krypto-Modul ohne Verzoegerung", async () => {
        // Testharness/Alt-Seite ohne crypto.js: kein Promise, kein Warten.
        const { replace } = await freshLoad({ dataset: null });
        delete window.crypto_session;

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("sagt anderen Tabs Bescheid — erst NACH der Loeschung", async () => {
        // Der Empfaenger in crypto.js verankert den Schluessel wieder, wenn die
        // IndexedDB-Zeile noch steht. Ein Broadcast vor dem Loeschen waere also
        // schlimmer als keiner.
        const { broadcast, resolveKeyDrop } = await freshLoad({ dataset: null, keyDropHangs: true });

        const laeuft = window.quickExit.trigger();
        await tick();
        expect(broadcast).not.toHaveBeenCalled();

        resolveKeyDrop();
        await laeuft;

        expect(broadcast).toHaveBeenCalledWith({ type: "key-cleared" });
    });

    it("meldet im Erfolgsfall nichts auf der Konsole", async () => {
        const { warn, broadcast } = await freshLoad({ dataset: null });

        await window.quickExit.trigger();

        expect(broadcast).toHaveBeenCalledWith({ type: "key-cleared" });
        expect(warn).not.toHaveBeenCalled();
    });

    it("liest die Schluesselzeile vor dem Broadcast zurueck", async () => {
        const { broadcast, hasPersistedSessionKey, clearSessionKey } = await freshLoad({ dataset: null });

        await window.quickExit.trigger();

        expect(clearSessionKey).toHaveBeenCalledTimes(1);
        expect(hasPersistedSessionKey).toHaveBeenCalledTimes(1);
        expect(broadcast).toHaveBeenCalledWith({ type: "key-cleared" });
    });

    it("sendet KEINEN Broadcast, wenn der Deckel greift", async () => {
        // R-L3-12: Der Empfaenger in crypto.js verankert einen noch
        // vorhandenen Schluessel WIEDER (cachedKey = row.cryptoKey). Ein
        // Broadcast nach Timeout koennte einem Fremd-Tab also den bereits
        // verworfenen Memory-Key zurueckgeben — schlimmer als gar keiner.
        vi.useFakeTimers();
        const { replace, broadcast, warn } = await freshLoad({ dataset: null, keyDropHangs: true });

        const laeuft = window.quickExit.trigger();
        await vi.advanceTimersByTimeAsync(window.quickExit.KEY_DROP_TIMEOUT_MS);
        await laeuft;

        expect(broadcast).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
        expect(String(warn.mock.calls[0][0])).toMatch(/nicht abgeschlossen/);
        // Der Schutz vor Haengern bleibt: verlassen wird trotzdem.
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("sendet KEINEN Broadcast, wenn die Loeschung scheitert", async () => {
        const { replace, broadcast, warn } = await freshLoad({ dataset: null, keyDropRejects: true });

        await window.quickExit.trigger();

        expect(broadcast).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
        expect(String(warn.mock.calls[0][0])).toMatch(/nicht nachgewiesen/);
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("sendet KEINEN Broadcast, wenn clearSessionKey den Fehlschlag meldet", async () => {
        // R-L3-13: crypto.js liefert seit Refs #2136 {persisted:false}, wenn der
        // IndexedDB-Delete gescheitert ist — vorher war das von einem Erfolg
        // nicht zu unterscheiden.
        const { broadcast, warn, replace, hasPersistedSessionKey } = await freshLoad({
            dataset: null,
            keyDropReportsFailure: true,
        });

        await window.quickExit.trigger();

        expect(broadcast).not.toHaveBeenCalled();
        // Gar nicht erst zurueckgelesen: der Melder hat schon Nein gesagt.
        expect(hasPersistedSessionKey).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("sendet KEINEN Broadcast bei synchroner Rueckkehr — nichts nachgewiesen", async () => {
        // Eine Fassung ohne Promise laesst sich nicht abwarten; sie darf
        // deshalb auch nicht als Nachweis durchgehen.
        const { broadcast, warn, replace } = await freshLoad({ dataset: null, keyDropSync: true });

        await window.quickExit.trigger();

        expect(broadcast).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("sendet KEINEN Broadcast, wenn die Zeile beim Ruecklesen noch da ist", async () => {
        // Zweiter Beleg (R-L3-13): auch eine Erfolgsmeldung wird nachgelesen.
        const { broadcast, warn, replace, hasPersistedSessionKey } = await freshLoad({
            dataset: null,
            keyRowRemains: true,
        });

        await window.quickExit.trigger();

        expect(hasPersistedSessionKey).toHaveBeenCalledTimes(1);
        expect(broadcast).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("sendet KEINEN Broadcast ohne Rueckleseschnittstelle", async () => {
        // Aeltere/fremde crypto.js-Fassung: sie kann {persisted:true} melden,
        // ohne dass es pruefbar waere.
        const { broadcast, warn } = await freshLoad({ dataset: null });
        delete window.crypto_session.hasPersistedSessionKey;

        await window.quickExit.trigger();

        expect(broadcast).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
    });

    it("sendet KEINEN Broadcast ohne Krypto-Modul — es wurde nichts geloescht", async () => {
        const { broadcast, warn, replace } = await freshLoad({ dataset: null });
        delete window.crypto_session;

        await window.quickExit.trigger();

        expect(broadcast).not.toHaveBeenCalled();
        expect(warn).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("navigiert auch ohne Sync-Orchestrator", async () => {
        const { replace } = await freshLoad({ dataset: null });
        delete window.syncOrchestrator;

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
    });
});

describe("Tab storage is cleared before leaving", () => {
    function seedTabStorage() {
        window.sessionStorage.setItem("htmx-history-cache", JSON.stringify([{ url: "/clients/", content: "<b>Pseudonym</b>" }]));
        window.sessionStorage.setItem("filters:/events/", JSON.stringify({ q: "name" }));
        window.sessionStorage.setItem("filters:/clients/", JSON.stringify({ q: "name" }));
    }

    afterEach(() => {
        window.sessionStorage.clear();
    });

    it("removes the htmx history snapshots and all filter keys", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        seedTabStorage();

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
        expect(window.sessionStorage.getItem("htmx-history-cache")).toBeNull();
        expect(window.sessionStorage.getItem("filters:/events/")).toBeNull();
        expect(window.sessionStorage.getItem("filters:/clients/")).toBeNull();
    });

    it("clears synchronously, so a hanging key deletion cannot delay it", async () => {
        const { replace, resolveKeyDrop } = await freshLoad({ dataset: online(), keyDropHangs: true });
        seedTabStorage();

        const running = window.quickExit.trigger();

        expect(window.sessionStorage.getItem("htmx-history-cache")).toBeNull();
        expect(window.sessionStorage.getItem("filters:/events/")).toBeNull();
        expect(replace).not.toHaveBeenCalled();
        resolveKeyDrop();
        await running;
    });

    it("removes entries written while the key deletion was still running", async () => {
        const { replace, resolveKeyDrop } = await freshLoad({ dataset: online(), keyDropHangs: true });

        const running = window.quickExit.trigger();
        seedTabStorage();
        resolveKeyDrop();
        await running;

        expect(replace).toHaveBeenCalled();
        expect(window.sessionStorage.getItem("htmx-history-cache")).toBeNull();
        expect(window.sessionStorage.getItem("filters:/events/")).toBeNull();
    });

    it("ends a running stopwatch measurement, also when sessionStorage access throws", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        window.localStorage.setItem("anlaufstelle.stopwatch", JSON.stringify({ dauer: { start: 1, paused: 0, pausedAt: null } }));
        const descriptor = Object.getOwnPropertyDescriptor(window, "sessionStorage");
        Object.defineProperty(window, "sessionStorage", {
            configurable: true,
            get() {
                throw new DOMException("denied", "SecurityError");
            },
        });
        try {
            await window.quickExit.trigger();
        } finally {
            if (descriptor) Object.defineProperty(window, "sessionStorage", descriptor);
            else delete window.sessionStorage;
        }

        expect(replace).toHaveBeenCalled();
        expect(window.localStorage.getItem("anlaufstelle.stopwatch")).toBeNull();
    });

    it("still leaves when sessionStorage access throws", async () => {
        const { replace, sendBeacon } = await freshLoad({ dataset: online() });
        const descriptor = Object.getOwnPropertyDescriptor(window, "sessionStorage");
        Object.defineProperty(window, "sessionStorage", {
            configurable: true,
            get() {
                throw new DOMException("denied", "SecurityError");
            },
        });
        try {
            await window.quickExit.trigger();
        } finally {
            if (descriptor) Object.defineProperty(window, "sessionStorage", descriptor);
            else delete window.sessionStorage;
        }

        expect(sendBeacon).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("still leaves when removing an entry throws", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        seedTabStorage();
        const failing = () => {
            throw new Error("quota");
        };
        const removeItem = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(failing);
        const clear = vi.spyOn(Storage.prototype, "clear").mockImplementation(failing);
        try {
            await window.quickExit.trigger();
        } finally {
            // Restore first: the shared cleanup hooks call Storage#clear().
            removeItem.mockRestore();
            clear.mockRestore();
        }

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });
});

describe("Referrer beim Sprung auf die Zielseite", () => {
    // Refs #2179: Das Dokument liefert in Produktion
    // ``Referrer-Policy: strict-origin-when-cross-origin``. Ein https->https-
    // Sprung auf eine fremde Origin schickt dem Sprungziel damit
    // ``Referer: https://<app-origin>/`` — dessen Server-Log verzeichnet, dass
    // unmittelbar zuvor eine Beratungs-Instanz offen war. Fuer ein Feature,
    // dessen Zweck Diskretion ist, ist das ein Informationsleck an einen
    // Dritten. Genau diese EINE Navigation wird referrerfrei gemacht, ohne die
    // Politik der uebrigen Links des Dokuments anzufassen.

    function referrerMetas() {
        return Array.from(document.head.querySelectorAll('meta[name="referrer"]'));
    }

    beforeEach(() => {
        // ``freshLoad`` setzt nur den ``<body>`` zurueck — der ``<head>`` der
        // jsdom-Umgebung ueberlebt den Modul-Neustart.
        referrerMetas().forEach((meta) => meta.parentNode.removeChild(meta));
    });

    afterEach(() => {
        referrerMetas().forEach((meta) => meta.parentNode.removeChild(meta));
    });

    it("haengt no-referrer in den <head>, BEVOR es navigiert", async () => {
        const { replace } = await freshLoad({ dataset: online() });

        // Die Reihenfolge ist der ganze Punkt: ein Meta, das erst NACH
        // ``location.replace`` im Dokument steht, kommt fuer die laufende
        // Navigation zu spaet. Deshalb wird der Zustand IM Moment des Sprungs
        // gelesen, nicht danach.
        let politikBeimSprung = "REPLACE-NICHT-GERUFEN";
        replace.mockImplementation(() => {
            const meta = document.head.querySelector('meta[name="referrer"]');
            politikBeimSprung = meta ? meta.getAttribute("content") : null;
        });

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
        expect(politikBeimSprung).toBe("no-referrer");
        // und es bleibt auch danach stehen (die Navigation laeuft asynchron weiter)
        expect(referrerMetas().map((meta) => meta.getAttribute("content"))).toEqual(["no-referrer"]);
    });

    it("ueberschreibt vorhandene Referrer-Politiken — im Sprungmoment, nicht danach", async () => {
        // ZWEI vorhandene ``meta[name=referrer]``: das prueft die
        // Entfernungs-Schleife (eines allein liefe auch mit einer Ersetzung
        // durch). Und wieder zaehlt der Zustand IM Moment des Sprungs: wuerde
        // eine vorhandene Politik erst NACH ``location.replace`` ersetzt,
        // traege die Navigation noch die alte — und der DOM sae hinterher
        // trotzdem richtig aus.
        ["unsafe-url", "origin"].forEach((content) => {
            const vorhanden = document.createElement("meta");
            vorhanden.setAttribute("name", "referrer");
            vorhanden.setAttribute("content", content);
            document.head.appendChild(vorhanden);
        });

        const { replace } = await freshLoad({ dataset: online() });

        let politikenBeimSprung = ["REPLACE-NICHT-GERUFEN"];
        replace.mockImplementation(() => {
            politikenBeimSprung = referrerMetas().map((meta) => meta.getAttribute("content"));
        });

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
        expect(politikenBeimSprung).toEqual(["no-referrer"]);
        expect(referrerMetas().map((meta) => meta.getAttribute("content"))).toEqual(["no-referrer"]);
    });

    it("laesst die Flucht laufen, wenn das Setzen der Politik scheitert", async () => {
        // Die Politik ist Best Effort: ein gesperrter ``<head>`` (Erweiterung,
        // exotische Umgebung) darf die Flucht nicht aufhalten — verdecken und
        // abmelden sind wichtiger als der Referer. Ohne das ``try/catch`` in
        // ``_suppressReferrer`` wuerde der Wurf das Promise ablehnen und
        // ``location.replace`` bliebe ungerufen.
        const { replace } = await freshLoad({ dataset: online() });
        const original = document.head.appendChild.bind(document.head);
        Object.defineProperty(document.head, "appendChild", {
            configurable: true,
            writable: true,
            value: () => {
                throw new Error("head gesperrt");
            },
        });
        try {
            await window.quickExit.trigger();
        } finally {
            Object.defineProperty(document.head, "appendChild", {
                configurable: true,
                writable: true,
                value: original,
            });
        }

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("warnt datenarm, wenn das Setzen der Politik an einer DOM-Ausnahme scheitert", async () => {
        // Still scheitern waere das Schlimmste: Betreiber und Support saehen
        // einen Schutz, den es in diesem Fenster nicht gab. Die Warnung ist
        // fest verdrahtet — weder die Zieladresse noch der Ausnahme-Text
        // gehoeren in eine Konsole, die in Screenshots, Fehlerberichten und
        // Bildschirmaufnahmen landet.
        const { replace, warn } = await freshLoad({ dataset: online() });
        const original = document.head.appendChild.bind(document.head);
        Object.defineProperty(document.head, "appendChild", {
            configurable: true,
            writable: true,
            value: () => {
                throw new Error("head gesperrt example.org/geheim");
            },
        });
        try {
            await window.quickExit.trigger();
        } finally {
            Object.defineProperty(document.head, "appendChild", {
                configurable: true,
                writable: true,
                value: original,
            });
        }

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
        expect(warn).toHaveBeenCalledTimes(1);
        expect(warn.mock.calls[0]).toHaveLength(1);
        const meldung = String(warn.mock.calls[0][0]);
        expect(meldung).toMatch(/Herkunft/);
        expect(meldung).not.toMatch(/example\.org/);
        expect(meldung).not.toMatch(/head gesperrt/);
    });

    it("warnt auch, wenn es gar keinen <head> gibt — und verlaesst trotzdem", async () => {
        const { replace, warn } = await freshLoad({ dataset: online() });
        Object.defineProperty(document, "head", { configurable: true, get: () => null });
        try {
            await window.quickExit.trigger();
        } finally {
            delete document.head; // Prototyp-Getter wieder freilegen
        }

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
        expect(warn).toHaveBeenCalledTimes(1);
        expect(String(warn.mock.calls[0][0])).toMatch(/Herkunft/);
    });

    it("verlaesst auch dann, wenn die Warnung selbst wirft", async () => {
        // Eine ersetzte oder kaputte ``console.warn`` (Erweiterung, Testharness)
        // darf die Flucht nicht verhindern — deshalb ist die Warnung selbst
        // gekapselt.
        const { replace, warn } = await freshLoad({ dataset: online() });
        const original = document.head.appendChild.bind(document.head);
        Object.defineProperty(document.head, "appendChild", {
            configurable: true,
            writable: true,
            value: () => {
                throw new Error("head gesperrt");
            },
        });
        warn.mockImplementation(() => {
            throw new Error("Konsole kaputt");
        });
        try {
            await window.quickExit.trigger();
        } finally {
            Object.defineProperty(document.head, "appendChild", {
                configurable: true,
                writable: true,
                value: original,
            });
        }

        expect(warn).toHaveBeenCalledTimes(1);
        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("macht auch die Offline-Flucht auf das Vorgabeziel referrerfrei", async () => {
        // Offline gibt es keinen Logout — der Sprung findet trotzdem statt,
        // und das Vorgabeziel ist ein Dritter (Wikipedia).
        const { replace } = await freshLoad({ dataset: null });

        let politikBeimSprung = "REPLACE-NICHT-GERUFEN";
        replace.mockImplementation(() => {
            const meta = document.head.querySelector('meta[name="referrer"]');
            politikBeimSprung = meta ? meta.getAttribute("content") : null;
        });

        await window.quickExit.trigger();

        expect(replace).toHaveBeenCalledWith(DEFAULT_URL);
        expect(politikBeimSprung).toBe("no-referrer");
    });
});

describe("Tastenkuerzel", () => {
    it("greift bei Strg+Umschalt+X auch aus einem fokussierten Eingabefeld", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        document.getElementById("feld").focus();

        press("X", { ctrlKey: true, shiftKey: true });
        await tick();

        expect(replace).toHaveBeenCalledTimes(1);
    });

    it("greift bei Cmd+Umschalt+X (macOS)", async () => {
        const { replace } = await freshLoad({ dataset: online() });

        press("x", { metaKey: true, shiftKey: true });
        await tick();

        expect(replace).toHaveBeenCalledTimes(1);
    });

    it("greift bei Umschalt+Esc", async () => {
        const { replace } = await freshLoad({ dataset: online() });

        press("Escape", { shiftKey: true });
        await tick();

        expect(replace).toHaveBeenCalledTimes(1);
    });

    it("greift NICHT bei blossem Esc", async () => {
        // Ein Character-Key-Shortcut ohne Modifier waere ein WCAG-2.1.4-Fall
        // und wuerde das Schliessen der mobilen Suche kapern.
        const { replace } = await freshLoad({ dataset: online() });

        press("Escape");
        await tick();

        expect(replace).not.toHaveBeenCalled();
    });

    it("greift NICHT bei Strg+X (Ausschneiden)", async () => {
        const { replace } = await freshLoad({ dataset: online() });

        press("x", { ctrlKey: true });
        await tick();

        expect(replace).not.toHaveBeenCalled();
    });

    it("konsumiert die Kuerzel exklusiv — kein zweiter window-Listener feuert mit", async () => {
        // Die mobile Suche haengt mit @keydown.escape.window am selben window
        // (_navigation_mobile.html). ``preventDefault`` allein haette sie nicht
        // gestoppt: sie haette waehrend der Flucht ihr Overlay geschlossen und
        // den Fokus umgesetzt.
        await freshLoad({ dataset: online() });
        const konkurrent = vi.fn();
        window.addEventListener("keydown", konkurrent);
        try {
            press("Escape", { shiftKey: true });
            await tick();
            expect(konkurrent).not.toHaveBeenCalled();

            press("X", { ctrlKey: true, shiftKey: true });
            await tick();
            expect(konkurrent).not.toHaveBeenCalled();
        } finally {
            window.removeEventListener("keydown", konkurrent);
        }
    });

    it("laesst blosses Esc unangetastet — die mobile Suche schliesst weiter", async () => {
        await freshLoad({ dataset: online() });
        const konkurrent = vi.fn();
        window.addEventListener("keydown", konkurrent);
        try {
            press("Escape");
            await tick();
            expect(konkurrent).toHaveBeenCalledTimes(1);
        } finally {
            window.removeEventListener("keydown", konkurrent);
        }
    });
});

describe("Zurueck-Navigation aus dem bfcache", () => {
    it("verdeckt und laedt neu, wenn die Seite restauriert wird", async () => {
        const { reload } = await freshLoad({ dataset: online() });

        window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));

        expect(overlay().hidden).toBe(false);
        expect(reload).toHaveBeenCalledTimes(1);
    });

    it("laesst einen normalen Seitenaufbau in Ruhe", async () => {
        const { reload } = await freshLoad({ dataset: online() });

        window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: false }));

        expect(overlay().hidden).toBe(true);
        expect(reload).not.toHaveBeenCalled();
    });

    it("laedt in der Offline-Shell nicht neu — dort gibt es kein Netz", async () => {
        const { reload } = await freshLoad({ dataset: null });

        window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));

        expect(reload).not.toHaveBeenCalled();
    });
});

describe("Sichtschutz", () => {
    it("bleibt aus, solange die Einrichtung ihn nicht aktiviert hat", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "0" }) });

        window.dispatchEvent(new Event("blur"));

        expect(overlay().hidden).toBe(true);
    });

    it("legt sich bei Fokusverlust ueber den Inhalt und nimmt ihn aus der Bedienung", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });

        window.dispatchEvent(new Event("blur"));

        expect(overlay().hidden).toBe(false);
        expect(document.getElementById("main-content").inert).toBe(true);
        expect(document.getElementById("nav-desktop").inert).toBe(true);
        expect(document.getElementById("main-content").style.visibility).toBe("hidden");
        expect(document.activeElement.id).toBe("privacy-screen-resume");
    });

    it("laesst kein Loch: auch der Skip-Link und die Knopfleiste sind stillgelegt", async () => {
        // Der Skip-Link haengt direkt am body, nicht in main oder nav — eine
        // Aufzaehlung "main + nav" haette ihn stehen lassen und die Blende
        // waere per Tabulator zu umgehen gewesen.
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });

        window.dispatchEvent(new Event("blur"));

        expect(document.getElementById("skip-link").inert).toBe(true);
        expect(document.getElementById("skip-link").style.visibility).toBe("hidden");
        expect(document.getElementById("quick-exit-bar").inert).toBe(true);
        // Die Blende selbst bleibt bedienbar, sonst gaebe es keine Freigabe.
        expect(overlay().inert).toBe(false);
        expect(overlay().style.visibility).toBe("");
    });

    it("nutzt aria-hidden, wenn der Browser kein inert kennt", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }), inert: false });

        window.dispatchEvent(new Event("blur"));

        expect(document.getElementById("main-content").getAttribute("aria-hidden")).toBe("true");
        expect(document.getElementById("main-content").style.visibility).toBe("hidden");
    });

    it("greift auch beim Tab-Wechsel (visibilitychange)", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });
        Object.defineProperty(document, "hidden", { configurable: true, get: () => true });

        document.dispatchEvent(new Event("visibilitychange"));

        expect(overlay().hidden).toBe(false);
        Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
    });

    it("gibt den Fokus nach der Freigabe an das Ausgangselement zurueck", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });
        const ausgang = document.getElementById("im-inhalt");
        ausgang.focus();

        window.dispatchEvent(new Event("blur"));
        expect(document.activeElement.id).toBe("privacy-screen-resume");

        document.getElementById("privacy-screen-resume").click();

        expect(overlay().hidden).toBe(true);
        expect(document.getElementById("main-content").inert).toBe(false);
        expect(document.getElementById("main-content").style.visibility).toBe("");
        expect(document.activeElement.id).toBe("im-inhalt");
    });

    it("gibt auch per Enter und Leertaste frei", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });

        window.dispatchEvent(new Event("blur"));
        press("Enter");
        expect(overlay().hidden).toBe(true);

        window.dispatchEvent(new Event("blur"));
        press(" ");
        expect(overlay().hidden).toBe(true);
    });

    it("loest sich NICHT von selbst — kein Timer, keine Bewegung (WCAG 2.2.1)", async () => {
        vi.useFakeTimers();
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });

        window.dispatchEvent(new Event("blur"));
        vi.advanceTimersByTime(10 * 60 * 1000);

        expect(overlay().hidden).toBe(false);
    });

    it("armiert nicht doppelt und ueberschreibt das gemerkte Element nicht", async () => {
        await freshLoad({ dataset: online({ privacyScreen: "1" }) });
        document.getElementById("im-inhalt").focus();

        window.dispatchEvent(new Event("blur"));
        window.dispatchEvent(new Event("blur"));
        document.getElementById("privacy-screen-resume").click();

        expect(document.activeElement.id).toBe("im-inhalt");
    });
});

// Refs #2352: Nach dem Schnell-Verlassen darf keine noch laufende Anfrage der
// alten Seite eine eigene Navigation (Login-Weiterleitung) starten — sie
// wuerde die Navigation zur neutralen Seite ueberschreiben.
describe("Schnell verlassen gegen spaete Antworten der alten Seite", () => {
    function htmxEvent(elt, name, detail = {}) {
        const event = new CustomEvent(name, { bubbles: true, cancelable: true, detail: { elt, ...detail } });
        elt.dispatchEvent(event);
        return event;
    }

    afterEach(() => {
        delete window.__logoutInFlight;
        delete window.__quickExitLeaving;
        delete window.htmx;
    });

    it("setzt die Logout-Marke, die zeitstrom-live-watch.js und sw-register.js lesen", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        const before = Date.now();

        document.getElementById("quick-exit-button").click();

        expect(typeof window.__logoutInFlight).toBe("number");
        expect(window.__logoutInFlight).toBeGreaterThanOrEqual(before);
        await tick();
        expect(replace).toHaveBeenCalledTimes(1);
        // Direkt vor der Navigation aufgefrischt: das Fenster der Leser laeuft
        // ab der Navigation, nicht ab dem Klick.
        expect(Date.now() - window.__logoutInFlight).toBeLessThan(10_000);
    });

    it("meldet das Verlassen sofort und unbefristet an andere Module der Seite", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        const heard = vi.fn();
        document.addEventListener("quick-exit:leaving", heard);
        try {
            document.getElementById("quick-exit-button").click();

            // Synchron beim Ausloesen, nicht erst nach dem Schluessel-Loeschen.
            expect(heard).toHaveBeenCalledTimes(1);
            expect(window.__quickExitLeaving).toBe(true);
            await tick();
            expect(replace).toHaveBeenCalledTimes(1);
            // Keine Frist: die Marke steht auch lange nach der Navigation.
            vi.useFakeTimers();
            vi.advanceTimersByTime(60_000);
            expect(window.__quickExitLeaving).toBe(true);
        } finally {
            vi.useRealTimers();
            document.removeEventListener("quick-exit:leaving", heard);
        }
    });

    it("verwirft eine HTMX-Antwort, die nach dem Ausloesen eintrifft (HX-Redirect)", async () => {
        await freshLoad({ dataset: online() });
        const poller = document.getElementById("im-inhalt");
        expect(htmxEvent(poller, "htmx:beforeRequest").defaultPrevented).toBe(false);

        document.getElementById("quick-exit-button").click();

        const onLoad = htmxEvent(poller, "htmx:beforeOnLoad");
        expect(onLoad.defaultPrevented).toBe(true);
    });

    it("laesst HTMX-Antworten vor dem Ausloesen unangetastet", async () => {
        await freshLoad({ dataset: online() });
        const poller = document.getElementById("im-inhalt");
        expect(htmxEvent(poller, "htmx:beforeOnLoad").defaultPrevented).toBe(false);
    });

    it("startet nach dem Ausloesen keine neue HTMX-Anfrage mehr", async () => {
        await freshLoad({ dataset: online() });
        const poller = document.getElementById("im-inhalt");

        document.getElementById("quick-exit-button").click();

        expect(htmxEvent(poller, "htmx:beforeRequest").defaultPrevented).toBe(true);
    });

    it("bricht laufende HTMX-Anfragen ab — und abgeschlossene nicht", async () => {
        await freshLoad({ dataset: online() });
        const trigger = vi.fn();
        window.htmx = { trigger };
        const laufend = document.getElementById("im-inhalt");
        const fertig = document.getElementById("nav-link");
        htmxEvent(laufend, "htmx:beforeRequest");
        htmxEvent(fertig, "htmx:beforeRequest");
        htmxEvent(fertig, "htmx:afterRequest");

        document.getElementById("quick-exit-button").click();

        expect(trigger).toHaveBeenCalledTimes(1);
        expect(trigger).toHaveBeenCalledWith(laufend, "htmx:abort");
    });

    it("bricht auch ohne htmx-Objekt per Ereignis mit elt-Detail ab", async () => {
        await freshLoad({ dataset: online() });
        const laufend = document.getElementById("im-inhalt");
        const seen = [];
        document.body.addEventListener("htmx:abort", (event) => seen.push(event.detail && event.detail.elt));
        htmxEvent(laufend, "htmx:beforeRequest");

        document.getElementById("quick-exit-button").click();

        expect(seen).toEqual([laufend]);
    });

    it("verlaesst auch dann, wenn der Abbruch wirft", async () => {
        const { replace } = await freshLoad({ dataset: online() });
        window.htmx = {
            trigger: () => {
                throw new Error("kaputt");
            },
        };
        htmxEvent(document.getElementById("im-inhalt"), "htmx:beforeRequest");

        document.getElementById("quick-exit-button").click();
        await tick();

        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });
});

describe("Facility switch of the shoulder-surfing protection", () => {
    const SWITCHED_OFF = { quickExitEnabled: "0", quickExitButton: "0", privacyScreen: "1" };

    const button = () => document.getElementById("quick-exit-button");
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const mirror = () => storedValue();
    const storeMirror = (config) => window.localStorage.setItem(STORAGE_KEY, JSON.stringify(config));
    const announce = (key = STORAGE_KEY) => window.dispatchEvent(new StorageEvent("storage", { key }));
    const config = (extra = {}) => ({
        url: "https://example.org/weather",
        privacyScreen: true,
        enabled: true,
        button: true,
        ...extra,
    });

    function shortcut(key, modifiers) {
        const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...modifiers });
        window.dispatchEvent(event);
        return event;
    }

    const SHORTCUTS = [
        ["x", { ctrlKey: true, shiftKey: true }],
        ["x", { metaKey: true, shiftKey: true }],
        ["Escape", { shiftKey: true }],
    ];

    async function expectInactive({ replace, sendBeacon }) {
        for (const [key, modifiers] of SHORTCUTS) {
            expect(shortcut(key, modifiers).defaultPrevented).toBe(false);
        }
        button().click();
        window.dispatchEvent(new Event("blur"));
        Object.defineProperty(document, "hidden", { configurable: true, value: true });
        document.dispatchEvent(new Event("visibilitychange"));
        delete document.hidden;
        await tick();

        expect(overlay().hidden).toBe(true);
        expect(sendBeacon).not.toHaveBeenCalled();
        expect(replace).not.toHaveBeenCalled();
        expect(slot().style.display).toBe("none");
    }

    it("is inactive on a page the server renders as switched off", async () => {
        const page = await freshLoad({ dataset: online(SWITCHED_OFF) });

        await expectInactive(page);
    });

    it("mirrors the switched-off state for the offline shells", async () => {
        await freshLoad({ dataset: online(SWITCHED_OFF) });

        expect(mirror()).toEqual(config({ enabled: false, button: false }));
    });

    // A view without own values hides nothing for a stored state alone: the session confirms it.
    const confirmedShell = (state) => ({
        dataset: { offlineShell: "", quickExitStateUrl: "/api/v1/offline/quick-exit/" },
        fetchResponse: { status: 200, json: () => Promise.resolve(state) },
    });
    const own = (extra = {}) => config({ scope: "facility-a", account: "account-a", revision: 1000, ...extra });

    it("stays inactive in an offline view once the session confirmed the switched-off state", async () => {
        storeMirror(own({ enabled: false, button: false }));

        const page = await freshLoad(confirmedShell(own({ enabled: false, button: false })));
        await tick();

        await expectInactive(page);
    });

    it("keeps protection in an offline view that only has a stored switched-off state", async () => {
        storeMirror(config({ enabled: false, button: false }));

        await freshLoad({ dataset: null });

        expect(slot().hidden).toBe(false);
        expect(shortcut("Escape", { shiftKey: true }).defaultPrevented).toBe(true);
    });

    it("hides only the button for the personal switch", async () => {
        storeMirror(own({ button: false }));

        const { replace } = await freshLoad(confirmedShell(own({ button: false })));
        await tick();

        expect(slot().style.display).toBe("none");
        window.dispatchEvent(new Event("blur"));
        expect(overlay().hidden).toBe(false);
        expect(shortcut("Escape", { shiftKey: true }).defaultPrevented).toBe(true);
        await tick();
        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("keeps the previous behaviour for a mirror written before the switch existed", async () => {
        storeMirror({ url: "https://example.org/weather", privacyScreen: true });

        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toEqual(config());
        expect(slot().style.display).toBe("");
        window.dispatchEvent(new Event("blur"));
        expect(overlay().hidden).toBe(false);
    });

    it("applies target and privacy screen again once the facility switches back on", async () => {
        storeMirror(config({ enabled: false, button: false }));

        const { replace } = await freshLoad({
            dataset: online({ quickExitEnabled: "1", quickExitButton: "1", privacyScreen: "1" }),
        });

        expect(mirror()).toEqual(config());
        window.dispatchEvent(new Event("blur"));
        expect(overlay().hidden).toBe(false);
        await window.quickExit.trigger();
        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("lets an open offline shell follow a switch-off made by another tab", async () => {
        storeMirror(own());
        const page = await freshLoad(confirmedShell(own()));
        await tick();
        window.dispatchEvent(new Event("blur"));
        expect(overlay().hidden).toBe(false);

        storeMirror(own({ enabled: false, button: false, revision: 1001 }));
        page.fetchSpy.mockImplementation(() => Promise.resolve({ status: 200, json: () => Promise.resolve(own({ enabled: false, button: false, revision: 1001 })) }));
        announce();

        // Until the session confirms the change, the button shows.
        expect(slot().hidden).toBe(false);
        await tick();
        await tick();
        // The screen that is already covering the content is released.
        expect(overlay().hidden).toBe(true);
        expect(document.getElementById("main-content").style.visibility).toBe("");
        await expectInactive(page);
    });

    it("lets an open offline shell follow a switch-on made by another tab", async () => {
        storeMirror(config({ enabled: false, button: false }));
        const { replace } = await freshLoad({ dataset: null });

        storeMirror(config());
        announce();

        expect(slot().style.display).toBe("");
        window.dispatchEvent(new Event("blur"));
        expect(overlay().hidden).toBe(false);
        expect(shortcut("Escape", { shiftKey: true }).defaultPrevented).toBe(true);
        await tick();
        expect(replace).toHaveBeenCalledWith("https://example.org/weather");
    });

    it("ignores storage events of other keys", async () => {
        storeMirror(config());
        await freshLoad({ dataset: null });

        storeMirror(config({ enabled: false, button: false }));
        announce("anlaufstelle.stopwatch");

        expect(slot().style.display).toBe("");
    });

    it("takes the personal switch from a page that renders no facility values", async () => {
        storeMirror(config());

        await freshLoad({ dataset: { quickExitButton: "0", quickExitLogoutUrl: LOGOUT_URL } });

        expect(window.quickExit.config()).toEqual(config({ button: false }));
        expect(slot().style.display).toBe("none");
    });

    it("keeps a server-rendered button when only the stored state says the facility is off", async () => {
        storeMirror(config({ enabled: false, button: false }));

        await freshLoad({ dataset: { quickExitLogoutUrl: LOGOUT_URL } });

        // Whose state it is stays unknown on a page without facility values.
        expect(slot().hidden).toBe(false);
        expect(shortcut("Escape", { shiftKey: true }).defaultPrevented).toBe(true);
    });

    it("does not let a leaving tab write its older configuration back", async () => {
        await freshLoad({ dataset: online({ quickExitEnabled: "1", quickExitButton: "1" }) });
        storeMirror(config({ enabled: false, button: false }));

        await window.quickExit.trigger();

        expect(mirror()).toEqual(config({ enabled: false, button: false }));
    });
});

describe("The button of a session-less document stays hidden until the state is applied", () => {
    const slot = () => document.querySelector("[data-quick-exit-slot]");

    it("is revealed when both switches are on", async () => {
        await freshLoad({ dataset: null });

        expect(slot().hidden).toBe(false);
    });

    it.each([
        ["the facility switched the protection off", { enabled: false }],
        ["the person hides the button", { button: false }],
    ])("is revealed although the stored state says %s, until the session confirms it", async (_reason, switches) => {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ url: DEFAULT_URL, ...switches }));

        await freshLoad({ dataset: null });

        expect(slot().hidden).toBe(false);
    });
});

describe("Privacy screen switched back on while a view is open", () => {
    const state = (extra = {}) => ({
        url: "https://example.org/weather",
        privacyScreen: true,
        enabled: true,
        button: true,
        scope: "facility-a",
        account: "account-a",
        revision: 1001,
        ...extra,
    });
    const store = (value) => window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    const announce = () => window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));

    // An open page of facility A switched off; a newer state of A switches it back on.
    async function openSwitchedOff({ focused, hidden = false }) {
        await freshLoad({
            dataset: online({ quickExitScope: "facility-a", quickExitAccount: "account-a", quickExitEnabled: "0", quickExitButton: "0", privacyScreen: "1", quickExitRevision: "1000" }),
        });
        vi.spyOn(document, "hasFocus").mockReturnValue(focused);
        vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
    }

    it("covers an unfocused view as soon as the new state arrives", async () => {
        await openSwitchedOff({ focused: false });

        store(state());
        announce();

        expect(overlay().hidden).toBe(false);
    });

    it("covers a view in a hidden tab", async () => {
        await openSwitchedOff({ focused: true, hidden: true });

        store(state());
        announce();

        expect(overlay().hidden).toBe(false);
    });

    it("leaves the view somebody is working in uncovered", async () => {
        await openSwitchedOff({ focused: true });

        store(state());
        announce();

        expect(overlay().hidden).toBe(true);
    });

    it("keeps the protection of its own values until the session confirms the change", async () => {
        await openSwitchedOff({ focused: false });

        store(state({ privacyScreen: false }));
        announce();

        expect(document.querySelector("[data-quick-exit-slot]").hidden).toBe(false);
        expect(overlay().hidden).toBe(false);
    });
});

describe("Open online tabs follow a newer state", () => {
    const state = (extra = {}) => ({
        url: "https://example.org/new",
        privacyScreen: false,
        enabled: true,
        button: true,
        scope: "facility-a",
        ...extra,
    });
    const store = (value) => window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    const announce = () => window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    const page = (extra = {}) =>
        online({ quickExitScope: "facility-a", quickExitEnabled: "1", quickExitButton: "1", ...extra });
    // The markup of these tests wraps the button in the slot that gets hidden.
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const exitKey = () => {
        const event = new KeyboardEvent("keydown", { key: "Escape", shiftKey: true, cancelable: true });
        window.dispatchEvent(event);
        return event;
    };

    it("records which facility the state belongs to", async () => {
        await freshLoad({ dataset: page() });

        expect(storedValue().scope).toBe("facility-a");
    });

    it("keeps the button and the exit when the other tab switches off, until the session confirms it", async () => {
        const { replace } = await freshLoad({ dataset: page() });

        store(state({ enabled: false, button: false }));
        announce();

        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
        await tick();
        expect(replace).toHaveBeenCalled();
    });

    it("switches on together with the other tab and leaves for the new target the session confirms", async () => {
        const { replace } = await freshLoad({
            dataset: page({ quickExitEnabled: "0", quickExitButton: "0", quickExitStateUrl: "/api/v1/offline/quick-exit/" }),
            fetchResponse: { status: 200, json: () => Promise.resolve(state()) },
        });

        store(state());
        announce();
        expect(slot().hidden).toBe(false);
        await tick();
        await tick();

        expect(exitKey().defaultPrevented).toBe(true);
        await tick();
        expect(replace).toHaveBeenCalledWith("https://example.org/new");
    });

    it("ignores the state of another facility", async () => {
        await freshLoad({ dataset: page() });

        store(state({ enabled: false, button: false, scope: "facility-b" }));
        announce();

        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
    });
});

describe("A newer state is never replaced by an older page", () => {
    const state = (extra = {}) => ({
        url: "https://example.org/newer",
        privacyScreen: false,
        enabled: false,
        button: false,
        scope: "facility-a",
        revision: 2000,
        ...extra,
    });
    const page = (revision, extra = {}) =>
        online({
            quickExitScope: "facility-a",
            quickExitEnabled: "1",
            quickExitButton: "1",
            quickExitRevision: String(revision),
            ...extra,
        });
    const store = (value) => window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    const stored = () => storedValue();
    const announce = () => window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const exitKey = () => {
        const event = new KeyboardEvent("keydown", { key: "Escape", shiftKey: true, cancelable: true });
        window.dispatchEvent(event);
        return event;
    };

    it("keeps the stored state when an older tab loads later, but applies the page's own values", async () => {
        store(state());

        await freshLoad({ dataset: page(1000) });

        // Online the values the server rendered for this page count (also after a restore).
        expect(stored()).toEqual(state());
        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
    });

    it("lets a newer page replace the stored state", async () => {
        store(state());

        await freshLoad({ dataset: page(3000) });

        expect(stored()).toMatchObject({ enabled: true, button: true, revision: 3000 });
        expect(slot().hidden).toBe(false);
    });

    it.each([
        ["an open offline view the session confirmed", { offlineShell: "", quickExitStateUrl: "/api/v1/offline/quick-exit/" }],
        ["an open online page", page(2000, { quickExitEnabled: "0", quickExitButton: "0" })],
    ])("shows the button when an older state arrives in %s, until the session confirms", async (_view, dataset) => {
        store(state());
        await freshLoad({ dataset, fetchResponse: { status: 200, json: () => Promise.resolve(state()) } });
        await tick();
        await tick();
        expect(slot().hidden).toBe(true);

        store(state({ enabled: true, button: true, revision: 1000 }));
        announce();

        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
    });
});

describe("Block page of an archived facility", () => {
    // The response carries no scope and no target: only the switches.
    const blockPage = (on) => ({
        quickExitLogoutUrl: LOGOUT_URL,
        quickExitEnabled: on ? "1" : "0",
        quickExitButton: on ? "1" : "0",
        privacyScreen: "1",
        quickExitRevision: "1000",
    });
    const slot = () => document.querySelector("[data-quick-exit-slot]");

    it.each([true, false])("puts the facility switches back into the emptied store (on: %s)", async (on) => {
        await freshLoad({ dataset: blockPage(on) });

        expect(storedValue()).toEqual({
            privacyScreen: true,
            enabled: on,
            button: on,
            revision: 1000,
        });
        expect(slot().hidden).toBe(!on);
    });

    it("applies the privacy screen of the facility", async () => {
        await freshLoad({ dataset: blockPage(true) });

        window.dispatchEvent(new Event("blur"));

        expect(overlay().hidden).toBe(false);
    });
});

describe("Quick exit on the offline layout", () => {
    // Its pages render no CSRF token: the shells are byte-identical for everybody.
    const offlineLayout = () => ({ offlineShell: "", quickExitLogoutUrl: LOGOUT_URL });
    const sentBody = (sendBeacon) =>
        new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.readAsText(sendBeacon.mock.calls[0][1]);
        });

    it("fetches a token and signs out before leaving", async () => {
        const csrfRefresh = vi.fn(() => Promise.resolve("FRESH"));
        const page = await freshLoad({ dataset: offlineLayout(), csrfToken: "", csrfRefresh });

        await window.quickExit.trigger();

        expect(page.sendBeacon).toHaveBeenCalledWith(LOGOUT_URL, expect.anything());
        expect(page.sendBeacon.mock.invocationCallOrder[0]).toBeLessThan(page.replace.mock.invocationCallOrder[0]);
        expect(await sentBody(page.sendBeacon)).toBe("csrfmiddlewaretoken=FRESH");
    });

    it("leaves although no server answers", async () => {
        const csrfRefresh = vi.fn(() => Promise.resolve(null));
        const page = await freshLoad({ dataset: offlineLayout(), csrfToken: "", csrfRefresh });

        await window.quickExit.trigger();

        expect(page.sendBeacon).not.toHaveBeenCalled();
        expect(page.replace).toHaveBeenCalled();
    });

    it("does not wait for a server that hangs", async () => {
        vi.useFakeTimers();
        const csrfRefresh = vi.fn(() => new Promise(() => {}));
        const page = await freshLoad({ dataset: offlineLayout(), csrfToken: "", csrfRefresh });

        const left = window.quickExit.trigger();
        await vi.advanceTimersByTimeAsync(1000);
        await left;

        expect(page.replace).toHaveBeenCalled();
    });
});

describe("An offline view takes over the current state while online", () => {
    const STATE_URL = "/api/v1/offline/quick-exit/";
    const view = () => ({ offlineShell: "", quickExitStateUrl: STATE_URL });
    const state = (extra = {}) => ({
        scope: "facility-a",
        url: "https://example.org/current",
        privacyScreen: false,
        enabled: true,
        button: true,
        revision: 2000,
        ...extra,
    });
    const answer = (body, status = 200) => ({ ok: true, status, json: () => Promise.resolve(body) });
    const store = (value) => window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    const stored = () => storedValue();
    const slot = () => document.querySelector("[data-quick-exit-slot]");

    it("applies and stores the fetched state", async () => {
        store(state({ enabled: false, button: false, revision: 1000 }));

        const page = await freshLoad({ dataset: view(), fetchResponse: answer(state()) });
        await tick();

        expect(page.fetchSpy).toHaveBeenCalledWith(STATE_URL, expect.objectContaining({ credentials: "same-origin" }));
        expect(slot().hidden).toBe(false);
        expect(stored()).toEqual(state());
    });

    it("keeps a stored state that is newer, and an outdated answer hides nothing", async () => {
        store(state({ enabled: false, button: false, revision: 3000 }));

        await freshLoad({ dataset: view(), fetchResponse: answer(state()) });
        await tick();

        expect(slot().hidden).toBe(false);
        expect(stored().revision).toBe(3000);
    });

    it("keeps the stored state when there is nothing to take over", async () => {
        store(state({ enabled: false, button: false }));

        await freshLoad({ dataset: view(), fetchResponse: answer({}) });
        await tick();

        expect(stored()).toEqual(state({ enabled: false, button: false }));
    });

    it("is not asked for by a page that carries its own values", async () => {
        const page = await freshLoad({
            dataset: online({ quickExitEnabled: "1", quickExitButton: "1", quickExitStateUrl: STATE_URL }),
        });

        expect(page.fetchSpy).not.toHaveBeenCalled();
    });
});


describe("Persisted quick-exit state cannot be rolled back", () => {
    it("keeps the newer off state for the next offline load after a competing old write", async () => {
        await freshLoad({ dataset: online({ quickExitScope: "facility-a", quickExitEnabled: "0", quickExitButton: "0", quickExitRevision: "2000" }) });
        // Another tab passed its comparison before this one wrote, then resumes.
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ scope: "facility-a", enabled: true, button: true, revision: 1000 }));
        await freshLoad({ dataset: null });
        expect(window.quickExit.config()).toMatchObject({ enabled: false, button: false, revision: 2000 });
    });

    it("never uses a leftover target on an archive block page", async () => {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ url: "https://example.org/previous-facility", revision: 1000 }));
        const page = await freshLoad({ dataset: { quickExitEnabled: "1", quickExitButton: "1", quickExitRevision: "2000", quickExitArchived: "1" } });
        await window.quickExit.trigger();
        expect(page.replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("shows the button on an open facility page when an archive page announces a change", async () => {
        const page = await freshLoad({ dataset: online({ quickExitScope: "facility-a", quickExitEnabled: "0", quickExitButton: "0", quickExitRevision: "1000", quickExitStateUrl: "/api/v1/offline/quick-exit/" }) });
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ archived: true, enabled: false, button: false, revision: 2000 }));
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
        await tick();
        // Whose archive it is stays unclear: the safe direction is a visible button.
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
        expect(document.querySelector("[data-quick-exit-slot]").hidden).toBe(false);
    });
});

describe("Archive changes are revalidated for the current session", () => {
    const stateUrl = "/api/v1/offline/quick-exit/";
    const announce = (state) => {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    };
    const archivePage = {
        quickExitArchived: "1", quickExitEnabled: "0", quickExitButton: "0",
        quickExitRevision: "1000", quickExitStateUrl: stateUrl,
    };
    const current = { scope: "facility-a", revision: 2000, enabled: true, button: true, url: "https://example.org/current" };

    it("shows the button on an archived page after reactivation while keeping its default target", async () => {
        const page = await freshLoad({ dataset: archivePage });
        announce(current);
        await tick();
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
        expect(document.querySelector("[data-quick-exit-slot]").hidden).toBe(false);
        await window.quickExit.trigger();
        expect(page.replace).toHaveBeenCalledWith(DEFAULT_URL);
    });

    it("does not adopt another facility's archived switches", async () => {
        const page = await freshLoad({ dataset: online({ quickExitScope: "facility-a", quickExitRevision: "1000", quickExitStateUrl: stateUrl }) });
        announce({ archived: true, revision: 3000, enabled: false, button: false });
        await tick();
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
        expect(document.querySelector("[data-quick-exit-slot]").hidden).toBe(false);
    });

    it("asks the session once for a change, also of an already adopted archive revision", async () => {
        const page = await freshLoad({ dataset: archivePage });
        announce({ archived: true, revision: 1000, enabled: false, button: false });
        await tick();
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
    });
});

describe("Another facility signs in on the same browser", () => {
    // Revisions count changes of all facilities; a facility changed earlier has a lower one.
    const foreign = { scope: "facility-a", enabled: false, button: false, privacyScreen: false, revision: 5000 };

    it("replaces the stored state of the other facility for the offline views", async () => {
        window.localStorage.setItem(`${STORAGE_KEY}:5000`, JSON.stringify(foreign));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(foreign));

        await freshLoad({
            dataset: online({ quickExitScope: "facility-b", quickExitEnabled: "1", quickExitButton: "1", quickExitRevision: "3000" }),
        });
        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toMatchObject({ enabled: true, button: true, revision: 3000 });
        expect(document.querySelector("[data-quick-exit-slot]").hidden).toBe(false);
    });

    it("still keeps a newer state of its own facility", async () => {
        window.localStorage.setItem(`${STORAGE_KEY}:5000`, JSON.stringify({ ...foreign, scope: "facility-b" }));

        await freshLoad({
            dataset: online({ quickExitScope: "facility-b", quickExitEnabled: "1", quickExitButton: "1", quickExitRevision: "3000" }),
        });
        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toMatchObject({ enabled: false, revision: 5000 });
    });
});

describe("A stored state is ordered only within its facility and account", () => {
    // Revisions count the changes of all facilities: a lower one of another facility is not older.
    const stateUrl = "/api/v1/offline/quick-exit/";
    const facilityA = { scope: "facility-a", account: "account-1", url: "https://example.org/a", enabled: false, button: false, privacyScreen: false, revision: 5000 };
    const facilityB = { scope: "facility-b", account: "account-2", url: "https://example.org/b", enabled: true, button: true, privacyScreen: false, revision: 3000 };
    const store = (state) => {
        window.localStorage.setItem(`${STORAGE_KEY}:${state.revision}`, JSON.stringify(state));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    };
    const announce = (state) => {
        store(state);
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    };
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const pageOf = (state) =>
        online({
            quickExitScope: state.scope,
            quickExitAccount: state.account,
            quickExitUrl: state.url,
            quickExitEnabled: state.enabled ? "1" : "0",
            quickExitButton: state.button ? "1" : "0",
            quickExitRevision: String(state.revision),
            quickExitStateUrl: stateUrl,
        });
    const answer = (state) => ({ status: 200, json: () => Promise.resolve(state) });

    it("lets an open offline view follow another facility with a lower revision", async () => {
        store(facilityA);
        await freshLoad({ dataset: { quickExitStateUrl: stateUrl }, fetchResponse: answer(facilityA) });
        await tick();
        await tick();
        expect(slot().hidden).toBe(true);

        // Another tab loaded a page of B; a slot of A may still be left over.
        announce(facilityB);

        expect(slot().hidden).toBe(false);
    });

    it("replaces a stored archive state when a page of another facility loads", async () => {
        await freshLoad({
            dataset: { quickExitArchived: "1", quickExitAccount: "account-1", quickExitEnabled: "0", quickExitButton: "0", privacyScreen: "0", quickExitRevision: "5000" },
        });
        await freshLoad({ dataset: pageOf(facilityB) });
        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toMatchObject({ enabled: true, button: true, revision: 3000 });
        expect(slot().hidden).toBe(false);
        const archived = Object.keys(window.localStorage).filter((key) => JSON.parse(window.localStorage.getItem(key)).archived);
        expect(archived).toEqual([]);
    });

    it("takes over the answer for another facility on an offline view and keeps it", async () => {
        store(facilityA);
        await freshLoad({ dataset: { quickExitStateUrl: stateUrl }, fetchResponse: answer(facilityB) });
        await tick();
        await tick();
        expect(slot().hidden).toBe(false);

        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toMatchObject({ enabled: true, button: true, revision: 3000 });
    });

    it("does not let a late answer for the previous account hide the button of the current one", async () => {
        const earlier = { ...facilityB, account: "account-1", button: false };
        const later = { ...facilityB, account: "account-2", button: true };
        store(earlier);
        let deliver;
        const page = await freshLoad({
            dataset: { quickExitStateUrl: stateUrl },
            fetchResponse: { status: 200, json: () => new Promise((resolve) => { deliver = resolve; }) },
        });
        await tick();
        // Nothing confirmed the stored state yet.
        expect(slot().hidden).toBe(false);

        announce(later);
        expect(slot().hidden).toBe(false);
        deliver(earlier);
        await tick();
        await tick();

        expect(slot().hidden).toBe(false);
        // The answer predates the change of account: the current session is asked again.
        expect(page.fetchSpy).toHaveBeenCalledTimes(2);
    });

    it("keeps an open page of a facility on the state of its own account", async () => {
        const own = { ...facilityB, account: "account-1", button: true };
        await freshLoad({ dataset: pageOf(own) });

        announce({ ...own, account: "account-2", button: false, revision: own.revision + 1 });

        expect(slot().hidden).toBe(false);
    });

    it("keeps the target of its own facility when another context is stored", async () => {
        const own = { ...facilityA, enabled: true, button: true };
        const page = await freshLoad({ dataset: pageOf(own), fetchResponse: answer({ ...facilityB, revision: 7000 }) });

        announce({ archived: true, account: "account-2", enabled: false, button: false, revision: 9000 });
        await tick();
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
        await window.quickExit.trigger();

        expect(page.replace).toHaveBeenCalledWith(own.url);
    });
});

describe("Only a confirmed state of the own context may hide the button", () => {
    // Online the server values of the page count. Offline and on open pages a stored
    // state applies only to its own facility and account; otherwise the button shows.
    const stateUrl = "/api/v1/offline/quick-exit/";
    const accountA = { scope: "facility-f", account: "account-a", url: "https://example.org/f", enabled: true, button: false, privacyScreen: false, revision: 1001 };
    const accountB = { ...accountA, account: "account-b", button: true };
    const write = (state) => {
        window.localStorage.setItem(`${STORAGE_KEY}:${state.revision}`, JSON.stringify(state));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    };
    const notify = () => window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const stored = () => storedValue();
    const exitKey = () => {
        const event = new KeyboardEvent("keydown", { key: "Escape", shiftKey: true, cancelable: true });
        window.dispatchEvent(event);
        return event;
    };
    const pageOf = (state, extra = {}) =>
        online({
            quickExitScope: state.scope,
            quickExitAccount: state.account,
            quickExitUrl: state.url,
            quickExitEnabled: state.enabled ? "1" : "0",
            quickExitButton: state.button ? "1" : "0",
            quickExitRevision: String(state.revision),
            ...extra,
        });

    it("does not let an answer for the previous account overwrite the state stored since", async () => {
        write(accountA);
        let deliver;
        const answers = [];
        const page = await freshLoad({
            dataset: { quickExitStateUrl: stateUrl },
            fetchResponse: { status: 200, json: () => new Promise((resolve) => answers.push(resolve)) },
        });
        deliver = answers[0];
        expect(slot().hidden).toBe(false);

        // Another tab stores B; the answer for A arrives before this tab is notified.
        write(accountB);
        deliver(accountA);
        await tick();
        await tick();

        expect(stored().account).toBe("account-b");
        expect(slot().hidden).toBe(false);
        notify();
        expect(slot().hidden).toBe(false);
        // The current session is asked again, and its answer counts.
        expect(page.fetchSpy).toHaveBeenCalledTimes(2);
        answers[1](accountB);
        await tick();
        await tick();
        expect(stored().account).toBe("account-b");
        expect(slot().hidden).toBe(false);
    });

    it("shows the button on an open page whose account changed, until it is reloaded", async () => {
        await freshLoad({ dataset: pageOf(accountA) });
        expect(slot().hidden).toBe(true);

        write({ ...accountB, button: false, revision: 1002 });
        notify();

        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
    });

    it("keeps protection and the own target when the same account now belongs to an archived facility", async () => {
        const own = { ...accountA, enabled: false, button: false };
        const page = await freshLoad({ dataset: pageOf(own, { quickExitStateUrl: stateUrl }) });

        write({ archived: true, account: own.account, enabled: false, button: false, revision: 2000 });
        notify();
        await tick();

        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
        await tick();
        expect(page.replace).toHaveBeenCalledWith(own.url);
    });

    it("keeps showing the button on an open archive page after reactivation and a later switch-off", async () => {
        const page = await freshLoad({
            dataset: { quickExitArchived: "1", quickExitAccount: accountA.account, quickExitEnabled: "0", quickExitButton: "0", privacyScreen: "0", quickExitRevision: "1000", quickExitStateUrl: stateUrl },
        });
        expect(slot().hidden).toBe(true);

        write({ ...accountA, button: true, revision: 1001 });
        notify();
        expect(slot().hidden).toBe(false);
        write({ ...accountA, enabled: false, button: false, revision: 1002 });
        notify();

        // The page cannot tell whether the active facility is its own: the button stays.
        expect(slot().hidden).toBe(false);
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);
    });

    it("shows the button for a newer state of its own facility and account until the session confirms", async () => {
        await freshLoad({ dataset: pageOf({ ...accountB }) });

        write({ ...accountB, button: false, revision: 1002 });
        notify();

        expect(slot().hidden).toBe(false);
    });
});

describe("A withdrawn confirmation does not come back", () => {
    // Every turn to the safe direction forgets the confirmed context: a later state
    // of that context (a late page, an outdated answer) must not hide the button.
    const stateUrl = "/api/v1/offline/quick-exit/";
    const accountA = { scope: "facility-f", account: "account-a", url: "https://example.org/f", enabled: true, button: false, privacyScreen: false, revision: 1001 };
    const accountB = { ...accountA, account: "account-b", button: true };
    const write = (state) => {
        window.localStorage.setItem(`${STORAGE_KEY}:${state.revision}`, JSON.stringify(state));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    };
    const announce = (state) => {
        write(state);
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
    };
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const stored = () => storedValue();
    const pageOf = (state) =>
        online({
            quickExitScope: state.scope,
            quickExitAccount: state.account,
            quickExitUrl: state.url,
            quickExitEnabled: state.enabled ? "1" : "0",
            quickExitButton: state.button ? "1" : "0",
            quickExitRevision: String(state.revision),
            quickExitStateUrl: stateUrl,
        });
    const pending = () => {
        const answers = [];
        const response = { status: 200, json: () => new Promise((resolve) => answers.push(resolve)) };
        return { answers, response };
    };

    it.each([
        ["the same", 0],
        ["a newer", 1],
    ])("keeps the button on an open page of A when a late page of A stores %s revision after B", async (_label, step) => {
        await freshLoad({ dataset: pageOf(accountA) });
        expect(slot().hidden).toBe(true);

        announce(accountB);
        expect(slot().hidden).toBe(false);
        announce({ ...accountA, revision: accountA.revision + step });

        expect(stored().account).toBe("account-a");
        expect(slot().hidden).toBe(false);
    });

    it("keeps the button on an open offline view when a late page of A stores A again after B", async () => {
        write(accountA);
        const page = await freshLoad({ dataset: { offlineShell: "", quickExitStateUrl: stateUrl } });
        page.fetchSpy.mockImplementation(() => Promise.reject(new TypeError("offline")));
        await tick();

        announce(accountB);
        await tick();
        expect(slot().hidden).toBe(false);
        announce({ ...accountA, revision: accountA.revision + 1 });
        await tick();

        expect(slot().hidden).toBe(false);
    });

    it("does not let an answer older than a stored state of its context hide the button", async () => {
        const off = { ...accountB, button: false, revision: 1001 };
        const on = { ...accountB, button: true, revision: 1002 };
        write(accountA);
        const { answers, response } = pending();
        await freshLoad({ dataset: { offlineShell: "", quickExitStateUrl: stateUrl }, fetchResponse: response });
        // The first answer confirms A; B then signs in and the view asks again.
        answers[0](accountA);
        await tick();
        await tick();
        announce(off);
        await tick();
        expect(answers).toHaveLength(2);
        // Another tab stores a newer state of B before the answer to this view arrives.
        announce(on);
        answers[1](off);
        await tick();
        await tick();

        expect(stored().revision).toBe(1002);
        expect(slot().hidden).toBe(false);
    });

    it("does not trust an answer when the device state changed and returned while it was on its way", async () => {
        write(accountA);
        const { answers, response } = pending();
        const page = await freshLoad({ dataset: { offlineShell: "", quickExitStateUrl: stateUrl }, fetchResponse: response });
        announce(accountB);
        announce({ ...accountA, revision: accountA.revision + 1 });
        answers[0]({ ...accountA, revision: accountA.revision + 1 });
        await tick();
        await tick();

        expect(slot().hidden).toBe(false);
        // The session is asked again; only that answer may confirm.
        expect(page.fetchSpy).toHaveBeenCalledTimes(2);
        answers[1]({ ...accountA, revision: accountA.revision + 1 });
        await tick();
        await tick();
        expect(slot().hidden).toBe(true);
    });
});

describe("A view without own values never takes the device state as its own", () => {
    // Offline shells and the offline page are the same for everybody: a stored state
    // may be another account's, so only an answer of the session may hide the button.
    const stateUrl = "/api/v1/offline/quick-exit/";
    const accountA = { scope: "facility-f", account: "account-a", url: "https://example.org/f", enabled: false, button: false, privacyScreen: false, revision: 1001 };
    const accountB = { ...accountA, account: "account-b", revision: 1002 };
    const write = (state) => {
        window.localStorage.setItem(`${STORAGE_KEY}:${state.revision}`, JSON.stringify(state));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    };
    const shell = () => ({ offlineShell: "", quickExitStateUrl: stateUrl, quickExitLogoutUrl: LOGOUT_URL });
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const exitKey = () => {
        const event = new KeyboardEvent("keydown", { key: "Escape", shiftKey: true, cancelable: true });
        window.dispatchEvent(event);
        return event;
    };
    const answer = (body) => ({ status: 200, json: () => Promise.resolve(body) });
    const failWrites = () =>
        vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
            throw new DOMException("full", "QuotaExceededError");
        });

    it("keeps the button and the protection on an offline view the session cannot confirm", async () => {
        write(accountA);
        const page = await freshLoad({ dataset: shell() });
        page.fetchSpy.mockImplementation(() => Promise.reject(new TypeError("offline")));
        await tick();

        expect(slot().hidden).toBe(false);
        expect(exitKey().defaultPrevented).toBe(true);
    });

    it("keeps the button when the session answers that it has no facility", async () => {
        write(accountA);
        await freshLoad({ dataset: shell(), fetchResponse: answer({}) });
        await tick();
        await tick();

        expect(slot().hidden).toBe(false);
    });

    it("hides it once the session confirms the stored state", async () => {
        write(accountA);
        await freshLoad({ dataset: shell(), fetchResponse: answer(accountA) });
        await tick();
        await tick();

        expect(slot().hidden).toBe(true);
    });

    it("shows the button on an open page when the storage is cleared", async () => {
        await freshLoad({
            dataset: online({ quickExitScope: accountA.scope, quickExitAccount: accountA.account, quickExitEnabled: "1", quickExitButton: "0", quickExitRevision: "1001" }),
        });
        expect(slot().hidden).toBe(true);

        window.localStorage.clear();
        window.dispatchEvent(new StorageEvent("storage", { key: null }));

        expect(slot().hidden).toBe(false);
    });

    it("shows the button and leaves no other account's state behind when an answer cannot be stored", async () => {
        write(accountA);
        const writes = failWrites();
        await freshLoad({ dataset: shell(), fetchResponse: answer(accountB) });
        await tick();
        await tick();
        writes.mockRestore();

        expect(slot().hidden).toBe(false);
        expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
        expect(window.localStorage.getItem(`${STORAGE_KEY}:${accountA.revision}`)).toBeNull();
    });

    it("leaves no other account's state behind when a page cannot store its own", async () => {
        write(accountA);
        const writes = failWrites();
        await freshLoad({
            dataset: online({ quickExitScope: accountB.scope, quickExitAccount: accountB.account, quickExitEnabled: "1", quickExitButton: "1", quickExitRevision: "1002" }),
        });
        writes.mockRestore();

        expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
        expect(slot().hidden).toBe(false);
    });
});

describe("Two archives of one account are told apart", () => {
    const archivePage = (archive) => ({
        quickExitArchived: "1", quickExitArchive: archive, quickExitAccount: "account-a",
        quickExitEnabled: "1", quickExitButton: "1", privacyScreen: "0", quickExitRevision: "1000",
    });
    const slot = () => document.querySelector("[data-quick-exit-slot]");

    it("does not let the archive of another facility hide the button of an open archive page", async () => {
        await freshLoad({ dataset: archivePage("archive-f") });
        expect(slot().hidden).toBe(false);

        const other = { archived: true, archive: "archive-g", account: "account-a", enabled: false, button: false, revision: 2000 };
        window.localStorage.setItem(`${STORAGE_KEY}:2000`, JSON.stringify(other));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(other));
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));

        expect(slot().hidden).toBe(false);
    });

    it("shows the button for a newer state of its own archive until the session confirms", async () => {
        await freshLoad({ dataset: archivePage("archive-f") });

        const own = { archived: true, archive: "archive-f", account: "account-a", enabled: true, button: false, revision: 2000 };
        window.localStorage.setItem(`${STORAGE_KEY}:2000`, JSON.stringify(own));
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(own));
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));

        expect(slot().hidden).toBe(false);
    });
});

describe("A page without a facility keeps its personal switch until another account appears", () => {
    const stateUrl = "/api/v1/offline/quick-exit/";
    const systemPage = (button) => ({ quickExitButton: button, quickExitStateUrl: stateUrl, quickExitLogoutUrl: LOGOUT_URL });
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const foreign = { scope: "facility-f", account: "account-b", url: "https://example.org/f", enabled: true, button: false, privacyScreen: false, revision: 1001 };

    it("hides the button by its own switch without asking for a stored state", async () => {
        window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...foreign, button: true }));
        const page = await freshLoad({ dataset: systemPage("0") });
        await tick();

        expect(slot().hidden).toBe(true);
        expect(page.fetchSpy).not.toHaveBeenCalled();
    });

    it("shows the button once another account stores its state", async () => {
        await freshLoad({ dataset: systemPage("0") });

        window.localStorage.setItem(STORAGE_KEY, JSON.stringify(foreign));
        window.dispatchEvent(new StorageEvent("storage", { key: STORAGE_KEY }));
        await tick();

        expect(slot().hidden).toBe(false);
    });
});

describe("Every change on the device withdraws the confirmation of every open page", () => {
    // Storage events are queued tasks with the old and new value of their slot, and
    // a tab may handle them only after several writes. Whatever they carry, an open
    // page shows the button until its own session confirms the state for exactly
    // this page again; offline it stays until the page is reloaded.
    const stateUrl = "/api/v1/offline/quick-exit/";
    const accountA = { scope: "facility-f", account: "account-a", url: "https://example.org/f", enabled: true, button: false, privacyScreen: false, revision: 1001 };
    const accountB = { ...accountA, account: "account-b", button: true };
    let queued = [];
    let writes = 0;
    // What another tab does when it stores a state; the events wait for ``deliver``.
    const set = (key, value) => {
        const oldValue = window.localStorage.getItem(key);
        window.localStorage.setItem(key, value);
        if (oldValue !== value) queued.push({ key, oldValue, newValue: value });
    };
    const store = (state) => {
        writes += 1;
        const value = JSON.stringify({ ...state, write: `other-tab-${writes}` });
        set(`${STORAGE_KEY}:${state.revision}`, value);
        set(STORAGE_KEY, value);
    };
    const deliver = () => {
        while (queued.length) window.dispatchEvent(new StorageEvent("storage", { ...queued.shift(), storageArea: window.localStorage }));
    };
    const slot = () => document.querySelector("[data-quick-exit-slot]");
    const pageOf = (state) =>
        online({
            quickExitScope: state.scope,
            quickExitAccount: state.account,
            quickExitUrl: state.url,
            quickExitEnabled: state.enabled ? "1" : "0",
            quickExitButton: state.button ? "1" : "0",
            quickExitRevision: String(state.revision),
            quickExitStateUrl: stateUrl,
        });
    const shell = () => ({ offlineShell: "", quickExitStateUrl: stateUrl, quickExitLogoutUrl: LOGOUT_URL });
    const pending = () => {
        const answers = [];
        const response = { status: 200, json: () => new Promise((resolve) => answers.push(resolve)) };
        return { answers, response };
    };
    const settle = async () => {
        await tick();
        await tick();
    };

    beforeEach(() => {
        queued = [];
    });

    it.each([
        ["the same", 0],
        ["a newer", 1],
    ])("shows the button on an open page of A that handles B and a late page of A (%s revision) together", async (_label, step) => {
        await freshLoad({ dataset: pageOf(accountA) });
        expect(slot().hidden).toBe(true);
        queued = [];

        store(accountB);
        store({ ...accountA, revision: accountA.revision + step });
        deliver();
        await settle();

        expect(slot().hidden).toBe(false);
    });

    it.each([
        ["before", true],
        ["after", false],
    ])("does not let an answer requested before B signed in hide the button, delivered %s the events", async (_label, early) => {
        store(accountA);
        queued = [];
        const { answers, response } = pending();
        await freshLoad({ dataset: shell(), fetchResponse: response });
        expect(answers).toHaveLength(1);

        store(accountB);
        store(accountA);
        if (early) {
            answers[0](accountA);
            await settle();
            expect(slot().hidden).toBe(false);
        }
        deliver();
        if (!early) {
            answers[0](accountA);
        }
        await settle();

        expect(slot().hidden).toBe(false);
    });

    it("stores a different value on every write, also for identical states", async () => {
        await freshLoad({ dataset: pageOf(accountA) });
        const first = [window.localStorage.getItem(STORAGE_KEY), window.localStorage.getItem(`${STORAGE_KEY}:1001`)];
        await freshLoad({ dataset: pageOf(accountA) });
        const second = [window.localStorage.getItem(STORAGE_KEY), window.localStorage.getItem(`${STORAGE_KEY}:1001`)];

        expect(second[0]).not.toBe(first[0]);
        expect(second[1]).not.toBe(first[1]);
    });

    it("shows the button on an open system page when a page stores the same values again", async () => {
        store(accountB);
        queued = [];
        await freshLoad({ dataset: { quickExitButton: "0", quickExitStateUrl: stateUrl, quickExitLogoutUrl: LOGOUT_URL } });
        expect(slot().hidden).toBe(true);

        store(accountB);
        deliver();
        await settle();

        expect(slot().hidden).toBe(false);
    });

    it("does not let an older answer hide the button the demo profile just switched back on", async () => {
        const off = { ...accountA, button: false };
        const on = { ...accountA, button: true };
        store(off);
        queued = [];
        const { answers, response } = pending();
        const page = await freshLoad({ dataset: shell(), fetchResponse: response });

        // The profile page stores the switched-on state with the same revision.
        store(on);
        deliver();
        answers[0](off);
        await settle();

        expect(slot().hidden).toBe(false);
        // Only the answer to a request sent after the change may confirm again.
        expect(page.fetchSpy).toHaveBeenCalledTimes(2);
        answers[1](on);
        await settle();
        expect(slot().hidden).toBe(false);
    });

    it("lets a restored page with a lower revision tell open views of its account", async () => {
        store({ ...accountA, revision: 1010 });
        const before = window.localStorage.getItem(STORAGE_KEY);
        await freshLoad({ dataset: pageOf({ ...accountA, button: true, revision: 1007 }) });

        expect(window.localStorage.getItem(STORAGE_KEY)).not.toBe(before);
    });

    it("shows the button on a confirmed offline view after a restored page with a lower revision", async () => {
        const stored = { ...accountA, revision: 1010 };
        store(stored);
        queued = [];
        const page = await freshLoad({ dataset: shell(), fetchResponse: { status: 200, json: () => Promise.resolve(stored) } });
        await settle();
        expect(slot().hidden).toBe(true);
        page.fetchSpy.mockImplementation(() => Promise.reject(new TypeError("offline")));

        store({ ...accountA, button: true, revision: 1007 });
        deliver();
        await settle();

        expect(slot().hidden).toBe(false);
    });

    it("shows the button on an open page when a newer state of its own context arrives", async () => {
        await freshLoad({ dataset: pageOf(accountA) });

        store({ ...accountA, revision: 1002 });
        deliver();
        await settle();

        expect(slot().hidden).toBe(false);
    });

    it("hides it again on an open page once its session confirms exactly this page", async () => {
        const { answers, response } = pending();
        const page = await freshLoad({ dataset: pageOf(accountA), fetchResponse: response });
        expect(page.fetchSpy).not.toHaveBeenCalled();

        store(accountB);
        deliver();
        await settle();
        expect(slot().hidden).toBe(false);
        expect(page.fetchSpy).toHaveBeenCalledTimes(1);

        // The request left between the two events of that write: it is asked again.
        answers[0](accountA);
        await settle();
        expect(slot().hidden).toBe(false);
        expect(answers).toHaveLength(2);
        answers[1](accountA);
        await settle();
        expect(slot().hidden).toBe(true);
    });

    it("keeps the button on an open page whose session now answers for another account", async () => {
        const { answers, response } = pending();
        await freshLoad({ dataset: pageOf(accountA), fetchResponse: response });

        store({ ...accountB, button: false });
        deliver();
        await settle();
        expect(answers).toHaveLength(1);
        answers[0]({ ...accountB, button: false });
        await settle();

        expect(slot().hidden).toBe(false);
    });

    it("keeps the button on an open page offline until it is reloaded", async () => {
        const page = await freshLoad({ dataset: pageOf(accountA) });
        page.fetchSpy.mockImplementation(() => Promise.reject(new TypeError("offline")));

        store(accountA);
        deliver();
        await settle();

        expect(slot().hidden).toBe(false);
    });
});
