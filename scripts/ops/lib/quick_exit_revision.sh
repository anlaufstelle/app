#!/usr/bin/env bash
# Quick-exit revisions after a restore (Refs #3098).
#
# Browsers keep the revision of the quick-exit state they took over and prefer a
# higher one of the same facility and account for their offline views. A
# restored backup puts the revisions back to the state of the backup, so a device
# could keep a switch that was changed after it. The SQL below restarts the
# sequence above every revision the replaced database issued and above the
# microseconds since the epoch, then lets each facility draw a new revision.

QUICK_EXIT_SEQUENCE="core_quick_exit_revision_seq"

# quick_exit_advance_sql <issued> — prints the SQL; <issued> is the last value of
# the replaced database (0 when there is none).
quick_exit_advance_sql() {
    local issued="${1:-0}"
    [[ "$issued" =~ ^[0-9]+$ ]] || issued=0
    printf "SELECT setval('%s', GREATEST((SELECT last_value FROM %s), %s, floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint)); UPDATE core_facility SET quick_exit_revision = quick_exit_revision + 1;\n" \
        "$QUICK_EXIT_SEQUENCE" "$QUICK_EXIT_SEQUENCE" "$issued"
}
