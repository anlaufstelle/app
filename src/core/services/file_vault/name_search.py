"""Search attachments by their original file name (Refs #2973).

The names are stored encrypted and no comparison value is indexed, so a search
decrypts the names of the selection it is handed. The caller passes a queryset
that already carries every visibility boundary.
"""

import unicodedata

from core.services.file_vault.encryption import safe_decrypt

#: Larger selections are refused before any name is decrypted.
FILENAME_SEARCH_MAX_FILES = 5000


class FilenameSearchTooLargeError(Exception):
    """The selection holds more files than one search decrypts."""


def _fold(value):
    """Canonical caseless form; the composed result keeps ``a`` apart from ``ä``."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", value).casefold())


def matching_attachment_ids(attachments, term, *, partial):
    """Return the ids whose original file name matches ``term``.

    ``partial`` matches any part of the name, otherwise the complete name.
    """
    rows = list(attachments.values_list("pk", "original_filename_encrypted")[: FILENAME_SEARCH_MAX_FILES + 1])
    if len(rows) > FILENAME_SEARCH_MAX_FILES:
        raise FilenameSearchTooLargeError
    needle = _fold(term)
    matches = []
    for pk, encrypted in rows:
        # No display fallback here: an unreadable name must not match anything.
        name = safe_decrypt(encrypted, default=None)
        if not isinstance(name, str):
            continue
        folded = _fold(name)
        if needle in folded if partial else needle == folded:
            matches.append(pk)
    return matches
