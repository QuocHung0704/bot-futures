"""Dòng tiền: candles.taker_buy_volume, candles.trade_count + bảng funding_rates.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("candles", sa.Column("taker_buy_volume", sa.Numeric(), nullable=True))
    op.add_column("candles", sa.Column("trade_count", sa.BigInteger(), nullable=True))
    op.create_table(
        "funding_rates",
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("funding_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("funding_rate", sa.Numeric(), nullable=False),
        sa.Column("mark_price", sa.Numeric(), nullable=True),
        sa.PrimaryKeyConstraint("symbol", "funding_time", name=op.f("pk_funding_rates")),
    )


def downgrade() -> None:
    op.drop_table("funding_rates")
    op.drop_column("candles", "trade_count")
    op.drop_column("candles", "taker_buy_volume")
