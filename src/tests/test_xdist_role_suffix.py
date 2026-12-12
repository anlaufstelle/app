from tests.conftest import xdist_role_suffix


def test_role_suffix_distinguishes_database_and_execution_slot(monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("MUTMUT_DB_SLOT", raising=False)
    db_prefix = "anlaufstelle_" + "a" * 48
    monkeypatch.setenv("POSTGRES_DB", f"{db_prefix}_x")
    serial_x = xdist_role_suffix()
    assert xdist_role_suffix() == serial_x

    monkeypatch.setenv("POSTGRES_DB", f"{db_prefix}_y")
    serial_y = xdist_role_suffix()
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    worker_y = xdist_role_suffix()
    monkeypatch.setenv("POSTGRES_DB", f"{db_prefix}_x")
    worker_x = xdist_role_suffix()
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
    worker_x_next = xdist_role_suffix()
    monkeypatch.delenv("PYTEST_XDIST_WORKER")
    monkeypatch.setenv("MUTMUT_DB_SLOT", "0")
    mutation_x = xdist_role_suffix()
    monkeypatch.setenv("MUTMUT_DB_SLOT", "1")
    mutation_x_next = xdist_role_suffix()

    suffixes = {serial_x, serial_y, worker_x, worker_x_next, worker_y, mutation_x, mutation_x_next}
    assert len(suffixes) == 7
    assert all(len(f"pin_cdb3_query_role_probe{suffix}".encode()) <= 63 for suffix in suffixes)
