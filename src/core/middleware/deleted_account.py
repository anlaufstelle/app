"""Middleware: refuses a request whose account was deleted while it was running."""

from django.db import IntegrityError, connection

from core.services.file_vault.policy import refuse_deleted_account


class DeletedAccountMiddleware:
    """Answers 403 instead of a server error if the signed-in account is gone (Refs #3356).

    Nearly every write names the acting account, in its rows or in its audit
    entry. The foreign keys are checked at commit, so a deletion of the account
    in the meantime ends the request there and nothing is stored. The reason is
    looked up only then: no write needs a lock on the account or another query.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        # Inside an open transaction the connection may refuse every query.
        if (
            isinstance(exception, IntegrityError)
            and not connection.in_atomic_block
            and getattr(request, "user", None) is not None
            and request.user.is_authenticated
        ):
            # Set here as well: the refusal ends the chain before the middleware
            # that keeps the analytics of the demo off error pages.
            request.suppress_demo_analytics = True
            refuse_deleted_account(request.user)
