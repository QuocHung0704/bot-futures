"""Dữ liệu thị trường: candles.quote_volume + bảng universe_snapshots.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("candles", sa.Column("quote_volume", sa.Numeric(), nullable=True))
    op.create_table(
        "universe_snapshots",
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("avg_quote_volume_usd", sa.Numeric(), nullable=False),
        sa.PrimaryKeyConstraint("month", "symbol", name=op.f("pk_universe_snapshots")),
    )


def downgrade() -> None:
    op.drop_table("universe_snapshots")
    op.drop_column("candles", "quote_volume")
