"""Read one key of a JSON object in a query, also when the key consists of digits.

Django's ``KeyTransform`` sends a key that parses as an integer (``"90"``) to
PostgreSQL as an array index, so ``data_json -> 90`` finds nothing in an
object. Field slugs may consist of digits only and always name an object key.
For every other key the generated SQL and its parameters equal Django's.

Only the lookups in ``SUPPORTED_LOOKUPS`` translate this expression itself and
so keep the key as text. Django builds its text lookups (``icontains``,
``startswith``, ``iexact`` …), the ``has_key`` family and nested keys from the
key name again and would read ``"90"`` as an index, so these raise
``FieldError``. Compare text with a lookup class built on ``ObjectKeyText``,
for example ``IContains(ObjectKeyText(slug, "data_json"), value)``, and test
for a key with ``data_json__has_key=slug``.
"""

from django.core.exceptions import FieldError
from django.db.models.fields.json import KeyTextTransform, KeyTransform

SUPPORTED_LOOKUPS = frozenset({"exact", "in", "isnull", "lt", "lte", "gt", "gte"})


def _unsupported(name):
    return FieldError(
        f"ObjectKey does not support {name!r}: Django would read a key of digits as an array index. "
        "Compare text with a lookup class built on ObjectKeyText, e.g. IContains(ObjectKeyText(key, source), value), "
        "and test for a key with <field>__has_key."
    )


class ObjectKey(KeyTransform):
    """The JSON value stored under ``key_name`` (``->``)."""

    def as_postgresql(self, compiler, connection):
        lhs, params, key_transforms = self.preprocess_lhs(compiler, connection)
        if len(key_transforms) > 1:
            # A key path already travels as text.
            return super().as_postgresql(compiler, connection)
        return f"({lhs} {self.postgres_operator} %s)", (*params, self.key_name)

    def get_lookup(self, lookup_name):
        if lookup_name not in SUPPORTED_LOOKUPS:
            raise _unsupported(lookup_name)
        return super().get_lookup(lookup_name)

    def get_transform(self, lookup_name):
        raise _unsupported(lookup_name)


class ObjectKeyText(ObjectKey, KeyTextTransform):
    """The value stored under ``key_name`` as text (``->>``)."""
