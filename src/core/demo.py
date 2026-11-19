"""Demo authentication constants shared by seed and offline bootstrap."""

from django.utils.translation import gettext_lazy as _

# Public password for synthetic demo accounts, never for production accounts.
DEMO_PASSWORD = "anlaufstelle2026"  # noqa: S105
DEMO_OFFLINE_BOOTSTRAP_PENDING = "demo_offline_bootstrap_pending"
DEMO_ENTRY_CONVERSION = "demo_entry_conversion"
DEMO_ENTRY_CONVERSION_NONCE = "demo_entry_conversion_nonce"
DEMO_OFFLINE_BOOTSTRAP_ERROR = _(
    "Offline-Schlüssel konnte nicht aktiviert werden. Bitte die Demo erneut starten oder regulär anmelden."
)
