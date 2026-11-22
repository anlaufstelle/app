"""Check rollback against both preference tables before reverting their schema."""

import pytest
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("global_model", [None, "PersonalListColumns", "SavedListFilter"])
def test_0224_rollback_preserves_preferences(global_model, facility, staff_user):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    target = [("core", "0219_merge_open_prs")]
    try:
        state = MigrationExecutor(connection).migrate([("core", "0224_extended_list_preferences")])
        for model_name in ("PersonalListColumns", "SavedListFilter"):
            model = state.apps.get_model("core", model_name)
            extra = {"definition_encrypted": {}, "name_encrypted": {}} if model_name == "SavedListFilter" else {}
            preference = model.objects.create(
                facility_id=facility.pk, owner_id=staff_user.pk, list_kind="clients", **extra
            )
            if model_name == global_model:
                model.objects.filter(pk=preference.pk).update(facility_id=None)
                global_pk = preference.pk
        if global_model:
            with pytest.raises(IrreversibleError, match="pre-upgrade backup"):
                MigrationExecutor(connection).migrate(target)
            assert state.apps.get_model("core", global_model).objects.filter(pk=global_pk, facility_id=None).exists()
        else:
            state = MigrationExecutor(connection).migrate(target)
            for model_name in ("PersonalListColumns", "SavedListFilter"):
                assert state.apps.get_model("core", model_name).objects.filter(facility_id=facility.pk).exists()
    finally:
        MigrationExecutor(connection).migrate(leaves)
