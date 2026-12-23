"""Admin fuer Organization + Facility (Refs #785, #958)."""

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import model_ngettext
from django.db import DatabaseError, OperationalError, connection, transaction
from django.db.models import ProtectedError
from django.db.models.deletion import Collector
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin

from core.admin.mixins import DeletionOvertakenError, DeletionReferences, SuperAdminOnlyAdminMixin
from core.admin_site import anlaufstelle_admin_site
from core.models import Facility, LegalHold, Organization, User
from core.packages.catalog import PACKAGE_INFO, list_packages
from core.retention.legal_holds import active_legal_holds
from core.services.audit.chain import lock_chains
from core.services.facility import ensure_settings_for_facility
from core.services.facility_bootstrap import ensure_facility_baseline

# After that many attempts a save under a new name waits for the key lock where it is (Refs #3360).
_RENAME_LOCK_ATTEMPTS = 5


def _package_choices():
    for name in list_packages():
        info = PACKAGE_INFO.get(name)
        label = name
        if info is not None:
            display_name = _(info.display_name)
            domain = _(info.domain)
            label = f"{display_name} — {domain}"
        yield name, label


class _FacilityGoneError(Exception):
    """The facility to save was deleted since the form read it."""


class FacilityAdminForm(forms.ModelForm):
    """Facility-Formular mit Katalogwahl ausserhalb des Datenmodells."""

    package = forms.ChoiceField(
        choices=_package_choices,
        initial="default",
        label=_("Paket"),
        help_text=_("Katalog für die Grundausstattung der neuen Einrichtung."),
    )

    class Meta:
        model = Facility
        fields = "__all__"


class FacilityAccounts(DeletionReferences):
    """The accounts whose facility the deletion of *facilities* clears, and the facility rows (Refs #3359).

    The order is the one of a change of the facility of an account: accounts,
    facility rows, chain locks, the rows each in primary-key order. Not the
    key lock: the facility of an account is no key column.

    The deletion clears the accounts after its chain locks. An audit entry
    that names one of them holds its chain lock and needs a key share lock on
    the account at commit, and the alarm scan locks the accounts it found
    before its chains.

    Clearing an account and removing the settings lock the facility row in
    the quick-exit trigger. An organization takes its facilities along, whose
    rows are not the targets of that deletion, so they are locked here. An
    account that is moved there meanwhile waits for the row.
    """

    def __init__(self, facilities):
        self._facilities = facilities
        self._accounts = User.objects.filter(facility__in=facilities)
        self._locked = set()

    def lock_before_targets(self):
        self._locked = set(self._accounts.order_by("pk").select_for_update(no_key=True).values_list("pk", flat=True))
        list(self._facilities.order_by("pk").select_for_update(no_key=True).values_list("pk", flat=True))

    def complete(self):
        # An account moved into one of the facilities after the lock is cleared as well.
        return set(self._accounts.values_list("pk", flat=True)) <= self._locked


class _HeldAccountsCollector(Collector):
    """Clears the facility only on accounts that this transaction holds (Refs #3360).

    A new account needs none of the locks of the deletion: its foreign key
    may refer to the facility until the facility row is deleted. Whoever holds
    such an account may wait for a chain lock of the deletion, so the deletion
    does not wait for it. An account that arrives after this lock keeps its
    facility, and the foreign key refuses the deletion.
    """

    def add_field_update(self, field, value, objs):
        if field.model is User:
            held = objs.select_for_update(no_key=True, nowait=True).values_list("pk", flat=True)
            objs = User.objects.filter(pk__in=list(held))
        super().add_field_update(field, value, objs)


# How the database refuses the deletion because of a row that arrived after the page was confirmed: an
# append-only audit or history entry, a foreign key, an account that somebody holds. A writer that does not wait
# for the gate of the facility first may hold the facility at commit and wait for a row the deletion has already
# removed, while the deletion waits for the facility; the database aborts one of the two.
_OVERTAKEN = {"P0001", "23503", "55P03", "40P01"}


class _KeptByLegalHold:
    """Name an active legal hold instead of asking for another attempt (Refs #3360).

    A hold that is active already is no late arrival, so another attempt
    would not help. The admin names it before the confirmation and again
    behind the locks, never with its reason. The guard of the model
    (``signals/facility_protection.py``) remains for a hold that arrives
    after that. Listed before the mixin that asks for the reasons.
    """

    # The path from a legal hold to the model of the admin, and what the admin says about one of its rows.
    held_by: str
    held_message: str

    def undeletable_reasons(self, request, pks):
        holds = active_legal_holds(LegalHold.objects.filter(**{f"{self.held_by}__in": pks}))
        return dict.fromkeys(holds.values_list(self.held_by, flat=True), str(self.held_message))

    def report_undeletable(self, request, undeletable):
        """Pass over what the confirmation page lists as staying."""
        self.message_user(
            request,
            gettext("%(count)d %(items)s nicht gelöscht: Es besteht eine aktive Aufbewahrungssperre.")
            % {"count": len(undeletable), "items": model_ngettext(self.opts, len(undeletable))},
            messages.WARNING,
        )


class _WholeDeletion:
    """Deletes a facility or an organization with everything in it, or nothing (Refs #3360).

    The confirmation page and the locks come first. What arrives after them
    makes the database refuse the deletion; the admin then says so instead of
    failing. The foreign keys are checked here and not at COMMIT, where no
    answer would be left.
    """

    def get_deleted_objects(self, objs, request):
        listed, counts, perms_needed, protected = super().get_deleted_objects(objs, request)
        # With a row that nobody may delete the page offers no confirmation: the row arrived since.
        if request.POST.get("post") and perms_needed and not protected:
            raise DeletionOvertakenError
        return listed, counts, perms_needed, protected

    def delete_model(self, request, obj):
        try:
            with transaction.atomic():
                collector = _HeldAccountsCollector(using=connection.alias, origin=obj)
                collector.collect([obj])
                collector.delete()
                connection.check_constraints()
        except DatabaseError as exc:
            # Django refuses the row under ``PROTECT`` itself; the confirmation page lists the earlier ones.
            if isinstance(exc, ProtectedError) or getattr(exc.__cause__, "sqlstate", None) in _OVERTAKEN:
                raise DeletionOvertakenError from exc
            raise


@admin.register(Organization, site=anlaufstelle_admin_site)
class OrganizationAdmin(_KeptByLegalHold, SuperAdminOnlyAdminMixin, _WholeDeletion, ModelAdmin):
    """Organization liegt ueber der Facility-Ebene -> nur super_admin (A2.3, Refs #1021)."""

    list_display = ("name", "created_at")
    search_fields = ("name",)
    held_by = "facility__organization"
    held_message = _(
        "Diese Organisation lässt sich nicht löschen, weil in einer ihrer Einrichtungen eine aktive "
        "Aufbewahrungssperre besteht. Archivieren Sie die Einrichtung stattdessen."
    )

    def deletion_references(self, pks):
        # The facilities of an organization go with it.
        return FacilityAccounts(Facility.objects.filter(organization__in=pks))


@admin.register(Facility, site=anlaufstelle_admin_site)
class FacilityAdmin(_KeptByLegalHold, SuperAdminOnlyAdminMixin, _WholeDeletion, ModelAdmin):
    """Facility liegt oberhalb der facility_admin-Zustaendigkeit -> nur super_admin (L1, Refs #1375).

    Wie ``Organization`` (A2.3) ist die Facility ein installationsweites
    Struktur-Objekt; ein facility_admin verwaltet Daten INNERHALB seiner
    Facility, nicht die Facility-Datensaetze selbst (Anlegen/Umbenennen/
    Loeschen). Vorher delegierten die Permissions an ``RoleBasedPermissionMixin``
    und liessen facility_admin vollen Zugriff. Da jetzt nur super_admin Zugriff
    hat, ist kein Facility-Scoping im Queryset mehr noetig (super_admin sieht
    ohnehin alle)."""

    list_display = ("name", "organization", "is_active", "created_at")
    list_filter = ("is_active", "organization")
    search_fields = ("name",)
    form = FacilityAdminForm
    held_by = "facility"
    held_message = _(
        "Diese Einrichtung lässt sich nicht löschen, weil dort eine aktive Aufbewahrungssperre besteht. "
        "Archivieren Sie die Einrichtung stattdessen."
    )

    def deletion_references(self, pks):
        return FacilityAccounts(Facility.objects.filter(pk__in=pks))

    def get_form(self, request, obj=None, **kwargs):
        """Paketwahl nur beim Anlegen zeigen; Bestandskatalog nie implizit wechseln."""
        form = super().get_form(request, obj, **kwargs)
        if obj is not None:
            form.base_fields.pop("package", None)
        return form

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        try:
            return super().changeform_view(request, object_id, form_url, extra_context)
        except _FacilityGoneError:
            # Refs #3360: the answer of the admin for an object that does not
            # exist; the transaction of the view rolled back.
            return self._get_obj_does_not_exist_redirect(request, self.opts, object_id)

    @staticmethod
    def _lock_row_and_chain(obj):
        """Lock the facility row and then its chain before the ``UPDATE``; tell whether the name changes.

        Facility rows come before chain locks, as for every other writer
        (Refs #3359), here without the key lock, so that others can still
        refer to the facility (Refs #3360). Only a new name needs the key
        lock. An audit entry waits for it at COMMIT while it holds the chain
        lock, and an upload refers to the row before it asks for the chain
        lock, so waiting for the key lock closes a cycle on either side of the
        chain lock. If somebody refers to the row right now, both locks are
        therefore given back until that transaction is over.
        """
        row = Facility.objects.filter(pk=obj.pk)
        for attempts_left in reversed(range(_RENAME_LOCK_ATTEMPTS)):
            try:
                with transaction.atomic():
                    renamed = obj.name != row.select_for_update(no_key=True).values_list("name", flat=True).get()
                    lock_chains([obj.pk])
                    if renamed:
                        row.select_for_update(nowait=attempts_left > 0).values_list("pk", flat=True).get()
                    return renamed
            except OperationalError as exc:
                if not attempts_left or getattr(exc.__cause__, "sqlstate", None) != "55P03":
                    raise
            with transaction.atomic():
                row.select_for_update().values_list("pk", flat=True).get()
                transaction.set_rollback(True)

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        """Sichert Einstellungen und Grundausstattung der Einrichtung (Refs #1884, #1970).

        Der Admin ist der einzige Laufzeit-Anlagepfad fuer eine Facility
        (``setup_facility`` legt die Zeile selbst an, ``core/seed/`` ist
        Fixture-Territorium). Der ``post_migrate``-Seed
        (``core/signals/settings_seed.py``) greift erst beim naechsten Deploy —
        bis dahin haette ``enforce_retention`` die neue Einrichtung
        uebersprungen und keine Aufbewahrungsfrist durchgesetzt.

        Bewusst hier statt in einem ``post_save``-Receiver auf ``Facility``:
        ein Signal wuerde jedes nachgelagerte ``Settings.objects.create``
        gegen den OneToOne-Primaerschluessel in einen ``IntegrityError``
        laufen lassen (die Testsuite tut das an gut fuenfzig Stellen), und die
        Tests, die das Verhalten OHNE ``Settings``-Zeile pruefen, waeren nicht
        mehr formulierbar. Ein Architektur-Guard
        (``test_architecture_guards_models.py``) pinnt stattdessen, dass kein
        zweiter Anlagepfad die Luecke still wieder aufreisst.

        Refs #1970 — die ``Settings``-Zeile allein macht eine Einrichtung noch
        nicht benutzbar: ohne Dokumentationstyp mit ``entity_type: event``
        bleibt die Typ-Auswahl in ``/events/new/`` leer und es laesst sich
        **kein einziger Kontakt** dokumentieren. ``ensure_facility_baseline``
        ist derselbe Einstieg, den ``setup_facility`` benutzt (Standardkatalog,
        Schichtfenster, Schnellvorlagen) — ein zweiter Weg mit abweichendem
        Ergebnis war genau die Falle aus Refs #1884.

        Der Aufruf haengt bewusst an ``change=False`` — Ausstatten beim
        Anlegen, nie beim Aendern. Die Leer-Pruefungen im Bootstrap arbeiten je
        Gruppe (Katalog, Zeitfenster, Schnellvorlagen); an einer bestehenden
        Einrichtung waere „leer" damit unweigerlich als „noch nicht ausgestattet"
        gelesen worden — obwohl leer hier ein **gepflegter** Zustand sein kann:
        eine per ``setup_facility --no-default-package`` bewusst katalogfrei
        angelegte Einrichtung haette beim ersten beliebigen Speichern
        (Umbenennen, ``is_active`` umschalten) den kompletten Standardkatalog
        bekommen, geloeschte Standardschichten waeren zurueckgekehrt. Der
        Auslieferungsstand laesst sich nur ausdruecklich nachziehen:
        ``manage.py load_package --default --facility <uuid>`` fuer den Katalog,
        Core -> Zeitfenster / Quick-Templates fuer den Rest.

        Die ``Settings``-Zeile eine Zeile hoeher laeuft dagegen weiter
        unbedingt (Refs #1884): sie ist ein 1:1-Pflichtsatz ohne bewusst leeren
        Zustand, ihr Fehlen ein Datenfehler und kein Betreiber-Entscheid.

        Zugriffsrechte: ``FacilityAdmin`` ist super_admin-only (L1, Refs #1375),
        und die ``FacilityScopeMiddleware`` setzt fuer super_admin
        ``app.is_super_admin`` — der Bypass-Zweig der ``facility_isolation``-
        Policies. Die Schreibzugriffe des Bootstraps in die FORCE-RLS-Tabellen
        (Dokumentationstypen, Feldvorlagen, Feldgruppen, Feldzuordnungen,
        Bedingungen, Schnellvorlagen, Zeitfenster) sind damit gedeckt, obwohl
        der Einrichtungs-Kontext des Requests auf eine ANDERE Einrichtung zeigt.

        Fehler werden nicht geschluckt: ein kaputter Auslieferungskatalog
        schlaegt durch und Djangos ``_changeform_view``-Transaktionsklammer
        nimmt die halb angelegte Einrichtung wieder mit — besser als eine
        Einrichtung, die es gibt, in der aber nichts dokumentiert werden kann.
        """
        try:
            renamed = change and self._lock_row_and_chain(obj)
        except Facility.DoesNotExist as exc:
            raise _FacilityGoneError from exc
        if change and not renamed:
            # Deferred, the unchanged name stays out of the UPDATE. Listed there, it takes the
            # key lock on the row, because the table has a BEFORE UPDATE trigger (Refs #3360).
            del obj.name
        super().save_model(request, obj, form, change)
        ensure_settings_for_facility(obj)
        if not change:
            package = str(form.cleaned_data.get("package") or "default") if form is not None else "default"
            ensure_facility_baseline(obj, package=package)
