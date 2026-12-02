from itertools import count

from django.utils.translation import gettext as _


def unique_copy_name(queryset, name, *, reserved_names=()):
    """Suggest a name within the source model's label length limit."""
    limit = queryset.model._meta.get_field("name").max_length
    for index in count(1):
        suffix = _(" (Kopie)") if index == 1 else _(" (Kopie %(number)s)") % {"number": index}
        candidate = name[: limit - len(suffix)] + suffix
        if candidate not in reserved_names and not queryset.filter(name=candidate).exists():
            return candidate
