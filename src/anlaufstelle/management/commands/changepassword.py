"""Set the password of an account on the command line.

Replaces Django's command of the same name (Refs #3356). That one reads the
account, waits for the operator and saves the whole row, which takes back
whatever was changed about the account meanwhile, and records nothing.
Arguments, questions and answers are the same; ``_get_pass`` and the options
are inherited. ``--database`` only accepts ``default``, the one database of an
installation.
"""

import getpass

from django.contrib.auth.management.commands import changepassword
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.views.decorators.debug import sensitive_variables

from core.models import User
from core.services.security import set_password_from_command_line

MAX_TRIES = 3


class Command(changepassword.Command):
    help = "Set the password of an account and revoke the old one."

    @sensitive_variables("password")
    def handle(self, *args, **options):
        username = options["username"] or getpass.getuser()
        account = User.objects.filter(username=username).first()
        if account is None:
            raise CommandError(f"user '{username}' does not exist")
        self.stdout.write(f"Changing password for user '{account}'")
        password = self._chosen_password(account)
        # The account may have changed while the operator typed; the password
        # is stored with the account as it is now.
        if set_password_from_command_line(account, password) is None:
            raise CommandError(f"user '{username}' does not exist")
        return f"Password changed successfully for user '{account}'"

    @sensitive_variables("password", "repeated")
    def _chosen_password(self, account):
        for _attempt in range(MAX_TRIES):
            password = self._get_pass()
            repeated = self._get_pass("Password (again): ")
            if password != repeated:
                self.stdout.write("Passwords do not match. Please try again.")
                continue
            try:
                validate_password(password, account)
            except ValidationError as err:
                self.stderr.write("\n".join(err.messages))
                continue
            return password
        raise CommandError(f"Aborting password change for user '{account}' after {MAX_TRIES} attempts")
