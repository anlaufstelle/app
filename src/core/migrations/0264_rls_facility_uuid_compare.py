"""Compare the facility column of every facility_isolation policy as uuid (Refs #3340).

All 37 facility_isolation policies compared ``facility_id::text`` with the
``app.current_facility_id`` setting. PostgreSQL keeps no statistics for that
expression and estimates it at a small fixed fraction of the rows. Under the
regular application role (NOSUPERUSER, NOBYPASSRLS) the page query of the
contacts list could therefore read every contact of the facility before it cut
the page. Compared as uuid, the planner uses the statistics of the column.

The subquery around the setting is evaluated once per statement instead of once
per checked row. The planner does not know its value and expects the average
share of a facility, whatever the size of the current one.

Setting -> effect of the comparison:

- missing (NULL) or empty: ``NULLIF`` yields NULL, no row matches;
- a facility primary key: the rows of that facility;
- anything else: the statement fails with SQLSTATE 22P02 as soon as it checks a
  row; without rows to check it finds none. Every writer of the setting stores a
  facility primary key or the empty string, so another value is a programming
  error.

Only the comparison changes. The super admin branch and the NULL branch of the
audit log WITH CHECK stay as they are, and ``ALTER POLICY`` keeps command, roles
and permissiveness of each policy. Forward and reverse are built from the same
table list; the reverse restores the text comparison.

``ALTER POLICY`` takes a short exclusive lock on each of the 37 tables, held
until the migration commits.
"""

from django.db import migrations

UUID_COMPARE = "facility_id = (SELECT NULLIF(current_setting('app.current_facility_id', true), '')::uuid)"
TEXT_COMPARE = "facility_id::text = current_setting('app.current_facility_id', true)"
SUPER_ADMIN = "current_setting('app.is_super_admin', true) = 'true'"

# Tables with their own facility column; USING also applies to writes.
DIRECT_TABLES = (
    "core_activity",
    "core_attachment",
    "core_banrevision",
    "core_case",
    "core_client",
    "core_deletionrequest",
    "core_documenttype",
    "core_event",
    "core_fieldtemplate",
    "core_importjob",
    "core_knowledgearticle",
    "core_knowledgearticlerevision",
    "core_legalhold",
    "core_offlineclientrevocation",
    "core_personaldashboardlayout",
    "core_personallistcolumns",
    "core_personalnote",
    "core_quicktemplate",
    "core_recentclientvisit",
    "core_rectificationrequest",
    "core_retentionproposal",
    "core_savedlistfilter",
    "core_settings",
    "core_shifthandovernote",
    "core_statisticssnapshot",
    "core_timefilter",
    "core_workitem",
)

# Tables with their own facility column and an explicit WITH CHECK equal to USING.
DIRECT_TABLES_WITH_CHECK = (
    "core_freetextreview",
    "core_reportdisplaysetting",
)

_CASES = "SELECT id FROM core_case WHERE {compare}"
_DOCUMENT_TYPES = "SELECT id FROM core_documenttype WHERE {compare}"

# Tables scoped through a parent row; USING also applies to writes.
JOIN_TABLES = (
    ("core_documenttypefield", f"document_type_id IN ({_DOCUMENT_TYPES})"),
    ("core_episode", f"case_id IN ({_CASES})"),
    ("core_eventhistory", "event_id IN (SELECT id FROM core_event WHERE {compare})"),
    (
        "core_fieldcondition",
        f"target_field_id IN (SELECT id FROM core_documenttypefield WHERE document_type_id IN ({_DOCUMENT_TYPES}))",
    ),
    ("core_fieldgroup", f"document_type_id IN ({_DOCUMENT_TYPES})"),
    ("core_milestone", f"goal_id IN (SELECT id FROM core_outcomegoal WHERE case_id IN ({_CASES}))"),
    ("core_outcomegoal", f"case_id IN ({_CASES})"),
)


def _alter_policies(compare: str) -> str:
    """ALTER POLICY statements that build all 37 policies around ``compare``."""
    direct = f"{compare} OR {SUPER_ADMIN}"
    policies = [(table, direct, None) for table in DIRECT_TABLES]
    policies += [(table, direct, direct) for table in DIRECT_TABLES_WITH_CHECK]
    # Audit entries written before a login carry no facility.
    policies.append(("core_auditlog", direct, f"facility_id IS NULL OR {direct}"))
    policies += [(table, f"{scope.format(compare=compare)} OR {SUPER_ADMIN}", None) for table, scope in JOIN_TABLES]
    return "\n".join(
        f"ALTER POLICY facility_isolation ON {table} USING ({using})"
        + (f" WITH CHECK ({check})" if check is not None else "")
        + ";"
        for table, using, check in policies
    )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0263_workitem_due_time"),
    ]

    operations = [
        migrations.RunSQL(
            sql=_alter_policies(UUID_COMPARE),
            reverse_sql=_alter_policies(TEXT_COMPARE),
        ),
    ]
