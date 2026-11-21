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
        <button type="button" id="quick-exit-button">Schnell verlassen</button>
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

    const fetchSpy = vi.fn(() => Promise.resolve({ ok: true }));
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

    window.getCsrfToken = () => "TOKEN/42";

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
        quickExitUrl: "https://example.org/wetter",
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

        expect(window.quickExit.config()).toEqual({ url: "https://example.org/wetter", privacyScreen: true });
        expect(JSON.parse(window.localStorage.getItem(STORAGE_KEY))).toEqual({
            url: "https://example.org/wetter",
            privacyScreen: true,
        });
    });

    it("liest offline den Spiegel, weil die Shell keine Konfiguration rendern darf", async () => {
        window.localStorage.setItem(
            STORAGE_KEY,
            JSON.stringify({ url: "https://example.org/wetter", privacyScreen: true })
        );

        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toEqual({ url: "https://example.org/wetter", privacyScreen: true });
    });

    it("faellt ohne Spiegel auf Vorgabeziel und abgeschalteten Sichtschutz zurueck", async () => {
        await freshLoad({ dataset: null });

        expect(window.quickExit.config()).toEqual({ url: DEFAULT_URL, privacyScreen: false });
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
        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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
        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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
        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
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

        expect(replace).toHaveBeenCalledWith("https://example.org/wetter");
    });
});
