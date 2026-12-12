"""Schema ban đầu: candles, symbols, derivatives_snapshots, signals, signal_events,
news_events, settings, setup_status + hypertable TimescaleDB.

Revision ID: 0001
Revises:
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Giá trị enum được chép cứng tại thời điểm tạo migration (không import từ app
# để migration cũ không đổi khi enum thay đổi sau này).
TIMEFRAMES = ("15m", "1h", "4h", "1d")
SIDES = ("LONG", "SHORT")
SETUPS = ("trend_pullback", "breakout_retest", "squeeze_breakout", "chase")
MODES = ("balanced", "high_winrate")
GRADES = ("A", "B")
STATES = (
    "PENDING",
    "ACTIVE",
    "TP1_HIT",
    "TP2_HIT",
    "CLOSED",
    "STOPPED",
    "CANCELLED",
    "CUT",
    "EXPIRED",
)
OPEN_STATES = ("ACTIVE", "PENDING", "TP1_HIT", "TP2_HIT")
SEVERITIES = ("urgent", "high", "medium", "low", "info")
EVENT_TYPES = (
    "state_change",
    "structure_break",
    "shock_candle",
    "volume_spike",
    "btc_move",
    "oi_drop",
    "funding_extreme",
    "divergence",
    "liquidity",
    "news_impact",
    "user_action",
    "reminder",
)
NEWS_KINDS = ("scheduled", "breaking")
SYMBOL_STATUSES = ("active", "delisted")


def _in(column: str, values: Sequence[str], *, nullable: bool = False) -> str:
    expr = f"{column} IN ({', '.join(repr(v) for v in values)})"
    return f"{column} IS NULL OR {expr}" if nullable else expr


def _check(table: str, column: str, values: Sequence[str], **kw: bool) -> sa.CheckConstraint:
    return sa.CheckConstraint(_in(column, values, **kw), name=op.f(f"ck_{table}_{column}"))


TZ = sa.DateTime(timezone=True)
NOW = sa.text("now()")
EMPTY_JSONB = sa.text("'{}'::jsonb")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")

    # --- candles (hypertable) ---
    op.create_table(
        "candles",
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("open_time", TZ, nullable=False),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("volume", sa.Numeric(), nullable=False),
        sa.PrimaryKeyConstraint("symbol", "timeframe", "open_time", name=op.f("pk_candles")),
        _check("candles", "timeframe", TIMEFRAMES),
    )
    op.execute(
        "SELECT create_hypertable('candles', 'open_time', "
        "chunk_time_interval => INTERVAL '7 days', "
        "create_default_indexes => FALSE)"
    )

    # --- symbols ---
    op.create_table(
        "symbols",
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("exchange", sa.Text(), nullable=False),
        sa.Column("base", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("volume_24h_usd", sa.Numeric(), nullable=True),
        sa.Column("spread_pct", sa.Numeric(), nullable=True),
        sa.Column("volume_rank", sa.Integer(), nullable=True),
        sa.Column("in_universe", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("excluded", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("listed_at", TZ, nullable=True),
        sa.Column("updated_at", TZ, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("symbol", name=op.f("pk_symbols")),
        _check("symbols", "status", SYMBOL_STATUSES),
    )
    op.create_index("ix_symbols_universe", "symbols", ["in_universe", "volume_rank"])

    # --- derivatives_snapshots (hypertable) ---
    op.create_table(
        "derivatives_snapshots",
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("ts", TZ, nullable=False),
        sa.Column("mark_price", sa.Numeric(), nullable=True),
        sa.Column("open_interest", sa.Numeric(), nullable=True),
        sa.Column("open_interest_usd", sa.Numeric(), nullable=True),
        sa.Column("funding_rate", sa.Numeric(), nullable=True),
        sa.Column("next_funding_at", TZ, nullable=True),
        sa.PrimaryKeyConstraint("symbol", "ts", name=op.f("pk_derivatives_snapshots")),
    )
    op.execute(
        "SELECT create_hypertable('derivatives_snapshots', 'ts', "
        "chunk_time_interval => INTERVAL '7 days', "
        "create_default_indexes => FALSE)"
    )

    # --- signals ---
    op.create_table(
        "signals",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("setup", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("is_chase", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("score", sa.SmallInteger(), nullable=False),
        sa.Column("grade", sa.Text(), nullable=False),
        sa.Column("entry_low", sa.Numeric(), nullable=False),
        sa.Column("entry_high", sa.Numeric(), nullable=False),
        sa.Column("entry_price", sa.Numeric(), nullable=False),
        sa.Column("sl", sa.Numeric(), nullable=False),
        sa.Column("current_sl", sa.Numeric(), nullable=True),
        sa.Column("tp1", sa.Numeric(), nullable=False),
        sa.Column("tp2", sa.Numeric(), nullable=False),
        sa.Column("tp3", sa.Numeric(), nullable=True),
        sa.Column("invalidation_level", sa.Numeric(), nullable=False),
        sa.Column("structure_level", sa.Numeric(), nullable=True),
        sa.Column("risk_pct", sa.Numeric(), nullable=False),
        sa.Column("state", sa.Text(), server_default="PENDING", nullable=False),
        sa.Column("reasons", postgresql.JSONB(), server_default=EMPTY_JSONB, nullable=False),
        sa.Column("created_at", TZ, server_default=NOW, nullable=False),
        sa.Column("updated_at", TZ, server_default=NOW, nullable=False),
        sa.Column("expires_at", TZ, nullable=True),
        sa.Column("filled_at", TZ, nullable=True),
        sa.Column("tp1_hit_at", TZ, nullable=True),
        sa.Column("tp2_hit_at", TZ, nullable=True),
        sa.Column("closed_at", TZ, nullable=True),
        sa.Column("exit_price", sa.Numeric(), nullable=True),
        sa.Column("result_r", sa.Numeric(), nullable=True),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signals")),
        _check("signals", "side", SIDES),
        _check("signals", "setup", SETUPS),
        _check("signals", "mode", MODES),
        _check("signals", "grade", GRADES),
        _check("signals", "state", STATES),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name=op.f("ck_signals_score_range")),
        sa.CheckConstraint("entry_low <= entry_high", name=op.f("ck_signals_entry_zone")),
    )
    op.create_index(
        "ix_signals_symbol_side_created", "signals", ["symbol", "side", "created_at"]
    )
    op.create_index("ix_signals_created_at", "signals", ["created_at"])
    op.create_index(
        "ix_signals_open_state",
        "signals",
        ["state"],
        postgresql_where=sa.text(_in("state", OPEN_STATES)),
    )

    # --- signal_events ---
    op.create_table(
        "signal_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), server_default="info", nullable=False),
        sa.Column("from_state", sa.Text(), nullable=True),
        sa.Column("to_state", sa.Text(), nullable=True),
        sa.Column("price", sa.Numeric(), nullable=True),
        sa.Column("r_at_event", sa.Numeric(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), server_default=EMPTY_JSONB, nullable=False),
        sa.Column("created_at", TZ, server_default=NOW, nullable=False),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signal_events")),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name=op.f("fk_signal_events_signal_id_signals"),
            ondelete="CASCADE",
        ),
        _check("signal_events", "type", EVENT_TYPES),
        _check("signal_events", "severity", SEVERITIES),
        _check("signal_events", "from_state", STATES, nullable=True),
        _check("signal_events", "to_state", STATES, nullable=True),
    )
    op.create_index(
        "ix_signal_events_signal_created", "signal_events", ["signal_id", "created_at"]
    )

    # --- news_events ---
    op.create_table(
        "news_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("scheduled_at", TZ, nullable=True),
        sa.Column("published_at", TZ, nullable=True),
        sa.Column("actual", sa.Text(), nullable=True),
        sa.Column("forecast", sa.Text(), nullable=True),
        sa.Column("previous", sa.Text(), nullable=True),
        sa.Column("impact", sa.Text(), nullable=True),
        sa.Column(
            "symbols",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("created_at", TZ, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_news_events")),
        sa.UniqueConstraint("source", "external_id", name="uq_news_events_source_external_id"),
        _check("news_events", "kind", NEWS_KINDS),
    )
    op.create_index("ix_news_events_scheduled_at", "news_events", ["scheduled_at"])
    op.create_index("ix_news_events_created_at", "news_events", ["created_at"])

    # --- settings ---
    op.create_table(
        "settings",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_at", TZ, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_settings")),
    )

    # --- setup_status ---
    op.create_table(
        "setup_status",
        sa.Column("setup", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("paused_reason", sa.Text(), nullable=True),
        sa.Column("rolling_n", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rolling_expectancy_r", sa.Numeric(), nullable=True),
        sa.Column("updated_at", TZ, server_default=NOW, nullable=False),
        sa.PrimaryKeyConstraint("setup", "mode", name=op.f("pk_setup_status")),
        _check("setup_status", "setup", SETUPS),
        _check("setup_status", "mode", MODES),
    )


def downgrade() -> None:
    op.drop_table("setup_status")
    op.drop_table("settings")
    op.drop_index("ix_news_events_created_at", table_name="news_events")
    op.drop_index("ix_news_events_scheduled_at", table_name="news_events")
    op.drop_table("news_events")
    op.drop_index("ix_signal_events_signal_created", table_name="signal_events")
    op.drop_table("signal_events")
    op.drop_index("ix_signals_open_state", table_name="signals")
    op.drop_index("ix_signals_created_at", table_name="signals")
    op.drop_index("ix_signals_symbol_side_created", table_name="signals")
    op.drop_table("signals")
    op.drop_table("derivatives_snapshots")
    op.drop_index("ix_symbols_universe", table_name="symbols")
    op.drop_table("symbols")
    op.drop_table("candles")
