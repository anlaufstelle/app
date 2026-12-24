"""Refuse what a device sends from another facility or account (Refs #3361).

A device keeps the facility an entry was written in and states it with the
transfer. An account that moved in the meantime would otherwise bring the entry
into its new facility: every view stores into ``request.current_facility``.
The move ends key and sessions (``core.signals.offline_invalidation``), but not
a transfer that has already opened its entries while somebody signs in in
another tab, nor sessions beyond the search limit of the revocation.

This middleware compares in one place before every view, so that forms,
permissions and the check for repeated transfers never see such an entry. It
runs in ``process_view``: the CSRF check comes before it, and so do the
redirects to the sign-in, to a forced password change and to the second
factor, which the device answers by waiting with the entry kept.

The answer tells the reason and no facility. It is the same for a facility
that exists, for one that does not and for a value that is no identifier.

Devices are shared. A transfer that opened the entries of one account can still
run when another account signs in, and the browser then sends them with the new
session. The device therefore states the account as well: the mark of the
sign-in whose key opened the entry, never one stored with the entry, which a
replaced server key would have outdated. That check comes first: an entry of
somebody else is not refused, it waits on the device for its own account,
whatever facility it names.

The headers protect against a mix-up, not against forgery: whoever states the
facility they are signed in to may write there anyway.
"""

from django.utils.crypto import constant_time_compare

from core.services.security.offline_keys import offline_account_mark
from core.views._offline_replay import (
    FACILITY_UNKNOWN,
    OFFLINE_ACCOUNT_HEADER,
    OFFLINE_FACILITY_HEADER,
    OFFLINE_REPLAY_HEADER,
    OTHER_FACILITY,
    other_account_transfer,
    refused_transfer,
)

#: The only write whose content can belong to no facility in particular.
_TASK_CREATE = "core:workitem_create"


class OfflineFacilityMiddleware:
    """Compare the stated account and facility with those the request would write as."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not request.user.is_authenticated:
            # The view sends this request to the sign-in.
            return None
        account = request.headers.get(OFFLINE_ACCOUNT_HEADER)
        if account and not constant_time_compare(account, offline_account_mark(request.user)):
            return other_account_transfer()
        stated = request.headers.get(OFFLINE_FACILITY_HEADER)
        if stated:
            facility = request.current_facility
            if facility is None or stated != str(facility.pk):
                return refused_transfer(OTHER_FACILITY)
            return None
        if self._is_task_without_reference(request):
            return refused_transfer(FACILITY_UNKNOWN)
        return None

    @staticmethod
    def _is_task_without_reference(request):
        """A waiting task of an earlier version that names neither a person nor a type.

        Such a task would be stored wherever the account is now. The other
        entries of a device name a record of their facility and fail in another
        one. Only the report about the export of a note has nothing to compare:
        without a stated facility it is not caught here, and ``views/offline.py``
        records it in the facility the account has now.

        The online form never carries the replay marker, also not when the
        service worker hands on its first attempt.
        """
        return (
            request.method == "POST"
            and bool(request.headers.get(OFFLINE_REPLAY_HEADER))
            and request.resolver_match.view_name == _TASK_CREATE
            and not any(request.POST.get(name, "").strip() for name in ("client", "document_type"))
        )
