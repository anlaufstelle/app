"""Password-reset form with a per-account mail cooldown (Refs #3232)."""

from __future__ import annotations

import logging

from django.contrib.auth.forms import PasswordResetForm
from django.core.mail import EmailMultiAlternatives
from django.template import loader

from core.services.security.recovery_mail import RESET_FLOW, mail_decision, release_mail

logger = logging.getLogger(__name__)


class CooldownPasswordResetForm(PasswordResetForm):
    """Send at most one reset mail per account within the cooldown.

    ``save()`` still walks every matching account. The view reads the
    outcome to decide on the audit row; the caller sees no difference.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mails_attempted = 0
        self.mails_suppressed = 0
        self.suppression_to_audit = False

    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        user = context["user"]
        send, audit_suppression = mail_decision(RESET_FLOW, user)
        if not send:
            self.mails_suppressed += 1
            if audit_suppression:
                self.suppression_to_audit = True
            return
        self.mails_attempted += 1
        # Django's own send_mail swallows a delivery error; the cooldown must
        # end in that case, because the mailbox received no working link.
        subject = "".join(loader.render_to_string(subject_template_name, context).splitlines())
        body = loader.render_to_string(email_template_name, context)
        message = EmailMultiAlternatives(subject, body, from_email, [to_email])
        if html_email_template_name is not None:
            message.attach_alternative(loader.render_to_string(html_email_template_name, context), "text/html")
        try:
            sent = message.send()
        except Exception:
            logger.exception("Failed to send password reset email to %s", user.pk)
            sent = 0
        if not sent:
            release_mail(RESET_FLOW, user)
