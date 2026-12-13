from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.storage import models  # noqa: F401
from app.storage.base import Base
from app.storage.enums import OPEN_STATES, TERMINAL_STATES, SignalState

EXPECTED_TABLES = {
    "candles",
    "symbols",
    "derivatives_snapshots",
    "signals",
    "signal_events",
    "news_events",
    "settings",
    "setup_status",
    "universe_snapshots",
    "funding_rates",
}


def test_all_tables_registered() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_ddl_compiles_for_postgres() -> None:
    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        str(CreateTable(table).compile(dialect=dialect))
        for index in table.indexes:
            str(CreateIndex(index).compile(dialect=dialect))


def test_state_check_contains_every_state() -> None:
    ddl = str(CreateTable(Base.metadata.tables["signals"]).compile(dialect=postgresql.dialect()))
    assert "ck_signals_state" in ddl
    for state in SignalState:
        assert f"'{state.value}'" in ddl


def test_open_and_terminal_states_partition() -> None:
    assert OPEN_STATES | TERMINAL_STATES == set(SignalState)
    assert not OPEN_STATES & TERMINAL_STATES
