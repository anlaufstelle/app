/**
 * Alpine-Komponenten fuer Login-/MFA-/PWA-Pfade.
 *
 * Alle Komponenten sind CSP-kompatibel (registriert via Alpine.data,
 * keine Inline-Objekte). Refs #669, #911.
 */

document.addEventListener("alpine:init", () => {
    /**
     * MFA-Login-Mode-Switch: ``totp`` vs. ``backup``.
     * Initial-Wert kommt aus ``data-initial-mode`` Attribut, sodass
     * Templates kein Inline-Objekt mehr brauchen.
     */
    Alpine.data("mfaModeSwitch", () => ({
        mode: "totp",
        init() {
            this.mode = this.$el.dataset.initialMode || "totp";
            this.$nextTick(() => this.focusCode(document.body));
        },
        switchMode() {
            const previous = document.activeElement;
            this.mode = this.mode === "totp" ? "backup" : "totp";
            this.$nextTick(() => this.focusCode(previous));
        },
        focusCode(previous) {
            const field = this.isBackup ? this.$refs.backupCode : this.$refs.totpCode;
            if (!field) return;
            // body means nobody holds the focus, e.g. the old field was just disabled.
            const unclaimed = () => [previous, document.body].includes(document.activeElement);
            if (!unclaimed()) return;
            const focus = () => {
                if (unclaimed() && !field.disabled) field.focus();
            };
            // x-show can reveal the field a frame after Alpine has enabled it (Refs #2957).
            if (field.getClientRects().length) focus();
            else requestAnimationFrame(focus);
        },
        get isTotp() {
            return this.mode === "totp";
        },
        get isBackup() {
            return this.mode === "backup";
        },
    }));

    /** Regenerate-Backup-Codes Toggle (auth/mfa_settings.html). */
    Alpine.data("regenerateBackupCodes", () => ({
        regenOpen: false,
        init() {
            this.regenOpen = this.$el.hasAttribute("data-open-regeneration");
            const rejected = this.$el.querySelector('[aria-invalid="true"]');
            if (!this.regenOpen || !rejected) return;
            this.$nextTick(() => {
                // x-show can reveal the panel a frame later; a hidden field takes no focus.
                if (rejected.getClientRects().length) rejected.focus();
                else requestAnimationFrame(() => rejected.focus());
            });
        },
        toggle() {
            this.regenOpen = !this.regenOpen;
        },
    }));

    /**
     * Backup-Codes-Confirmation + Aktionen (auth/mfa_backup_codes.html).
     *
     * Refs #1118: Der CSP-Build (alpine-csp.min.js) kann keine Inline-
     * Ausdrücke auswerten — weder `!confirmed` noch die früheren Inline-
     * `@click`-Handler für Download/Drucken. Solche geworfenen Ausdrucks-
     * Fehler legten die ganze Komponente lahm, sodass `x-model="confirmed"`
     * nicht mehr synchronisierte und der Bestätigungs-Button nie korrekt
     * (de)aktiviert wurde. Daher: alles als registrierte Methoden/Getter.
     */
    Alpine.data("backupCodesAcknowledge", () => ({
        confirmed: false,
        // Result of the last copy attempt, rendered into two always-present
        // live regions (success: role=status, failure: role=alert). The texts
        // are translated server-side and read from data attributes on the root.
        copyStatus: "",
        copyError: "",
        get notConfirmed() {
            return !this.confirmed;
        },
        // `x-model` funktioniert im CSP-Build nicht (erzeugt eine nicht
        // auswertbare Zuweisung `confirmed = …`). Daher den Checkbox-Zustand
        // per @change-Handler aus dem Element selbst übernehmen (Refs #1118).
        syncConfirmed() {
            this.confirmed = this.$el.checked;
        },
        _collectCodes() {
            return Array.from(
                document.querySelectorAll("#backup-codes-list li")
            )
                .map((li) => li.textContent.trim())
                .join("\n");
        },
        /**
         * Copy the codes and report the outcome. Success is announced only
         * after ``writeText`` resolved; a missing Clipboard API, a denied
         * permission or any other failure shows an error that points to the
         * download/print alternatives. The server-side "saved" confirmation
         * does not depend on this result (Refs #2613).
         */
        async copyCodes() {
            const messages = this.$root.dataset;
            this.copyStatus = "";
            this.copyError = "";
            try {
                const clipboard = navigator.clipboard;
                if (!clipboard || typeof clipboard.writeText !== "function") {
                    throw new Error("Clipboard API unavailable");
                }
                await clipboard.writeText(this._collectCodes());
            } catch {
                await this._announce("copyError", messages.copyError || "");
                return;
            }
            await this._announce("copyStatus", messages.copySuccess || "");
        },
        /**
         * Set a live-region message only after the emptied region was rendered,
         * so an identical result on a repeated click is announced again.
         */
        async _announce(field, text) {
            await this.$nextTick();
            this[field] = text;
        },
        downloadCodes() {
            const blob = new Blob([this._collectCodes() + "\n"], {
                type: "text/plain",
            });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = "anlaufstelle-backup-codes.txt";
            a.click();
            URL.revokeObjectURL(url);
        },
        printCodes() {
            window.print();
        },
    }));

    /** PWA Install-Prompt (auth/login.html). */
    Alpine.data("pwaInstallPrompt", () => ({
        installPrompt: null,
        showInstall: false,
        showIos: false,
        init() {
            window.addEventListener("beforeinstallprompt", (event) => {
                event.preventDefault();
                this.installPrompt = event;
                this.showInstall = true;
            });
            if (
                /iPhone|iPad|iPod/.test(navigator.userAgent) &&
                !navigator.standalone
            ) {
                this.showIos = true;
            }
        },
        triggerInstall() {
            if (!this.installPrompt) return;
            this.installPrompt.prompt();
            this.installPrompt.userChoice.then(() => {
                this.showInstall = false;
            });
        },
    }));

    /**
     * Klarsicht-Toggle fuer Passwortfelder (Refs #1049).
     * Default verborgen (NIST SP 800-63B); Reveal ist eine bewusste
     * Nutzeraktion. Die i18n-Labels kommen aus data-Attributen des
     * Komponenten-Elements (data-label-show / data-label-hide).
     */
    Alpine.data("passwordToggle", () => ({
        show: false,
        labelShow: "",
        labelHide: "",
        init() {
            this.labelShow = this.$root.dataset.labelShow || "";
            this.labelHide = this.$root.dataset.labelHide || "";
        },
        toggle() {
            this.show = !this.show;
        },
        get hidden() {
            return !this.show;
        },
        get inputType() {
            return this.show ? "text" : "password";
        },
        get pressed() {
            return this.show ? "true" : "false";
        },
        get toggleLabel() {
            return this.show ? this.labelHide : this.labelShow;
        },
    }));
});

// Passkey-Registrierung (ADR-032, Refs #1492): Das mitgelieferte, CSP-strikte
// django-otp-webauthn-Bundle feuert nach erfolgreicher Registrierung ein
// bubbelndes ``otp_webauthn.register_complete``-Event. Auf der 2FA-Einstellungs-
// seite laden wir dann neu, damit der frisch registrierte Passkey in der Liste
// erscheint. Nur aktiv, wenn die Registrierungs-Markup-Insel vorhanden ist —
// kein Inline-Script, kein eval (CSP script-src 'self').
document.addEventListener("DOMContentLoaded", () => {
    if (!document.getElementById("passkey-registration-placeholder")) {
        return;
    }
    document.addEventListener("otp_webauthn.register_complete", () => {
        window.location.reload();
    });
});
