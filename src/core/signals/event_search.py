"""Keep person, case and contact indexes current on ordinary model saves."""

from __future__ import annotations

from django.db.models.signals import pre_save
from django.dispatch import receiver

from core.models import Case, Client, Event
from core.services.search_index import clears_search_index, compute_record_search_text


@receiver(pre_save, sender=Client)
@receiver(pre_save, sender=Case)
@receiver(pre_save, sender=Event)
def _refresh_event_search_text(sender, instance, update_fields=None, **kwargs):
    if update_fields is not None and not {"data_json", "search_text"}.intersection(update_fields):
        return
    if clears_search_index(instance, update_fields):
        instance.search_text = ""
        return
    if instance.data_json and (update_fields is None or "data_json" in update_fields):
        from core.services.dynamic_protection import lock_dynamic_protection

        lock_dynamic_protection(instance.facility_id)
        instance._encrypt_sensitive_fields()
    instance.search_text = compute_record_search_text(instance)
