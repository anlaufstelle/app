"""Projekt-App-Konfigurationen."""

from django.apps import AppConfig
from django.contrib.staticfiles.apps import StaticFilesConfig


class ProjectStaticFilesConfig(StaticFilesConfig):
    """collectstatic ohne die Tailwind-Build-Quelle (Refs #1480).

    ``css/input.css`` ist die Tailwind-QUELLE; ausgeliefert wird nur das
    kompilierte ``css/styles.css``. Seit v4 beginnt die Quelle mit
    ``@import "tailwindcss"`` — wird sie mit eingesammelt, versucht das
    Manifest-Post-Processing (HashedFilesMixin) den Bare-Import
    ``tailwindcss`` als Static-Asset aufzuloesen und collectstatic bricht
    mit ``MissingFileError`` ab (Prod-/Docker-Build, E2E-Workflow).
    """

    ignore_patterns = [*StaticFilesConfig.ignore_patterns, "css/input.css"]


class ProjectCommandsConfig(AppConfig):
    """Commands of the project that replace one of Django with the same name (Refs #3356).

    Django takes the command of the app that comes first in ``INSTALLED_APPS``,
    and ``core`` comes after ``django.contrib.auth``. Moving it in front would
    give all of ``core`` precedence there for the sake of one command. This app
    holds nothing but ``management/commands``.
    """

    name = "anlaufstelle"
    verbose_name = "Anlaufstelle"
