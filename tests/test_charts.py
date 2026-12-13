"""Ảnh chart PNG."""

import numpy as np
import pandas as pd

from app.charts.render import _level_labels, render_chart
from app.strategies.base import Levels

PNG = b"\x89PNG\r\n\x1a\n"


def _candles(n: int = 300) -> pd.DataFrame:
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.005, n)))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({
        "open_time": pd.date_range("2025-01-01", periods=n, freq="1h", tz="UTC"),
        "open": open_, "high": np.maximum(open_, close) * 1.002,
        "low": np.minimum(open_, close) * 0.998, "close": close, "volume": rng.lognormal(8, .3, n),
    })  # fmt: skip


def _levels(c: float) -> Levels:
    return Levels(entry_price=c, entry_low=c * 0.998, entry_high=c * 1.002, sl=c * 0.98,
                  tp1=c * 1.02, tp2=c * 1.04, tp3=c * 1.06, invalidation_level=c * 0.9805,
                  structure_level=c * 0.9805)  # fmt: skip


def test_render_plain_and_with_levels() -> None:
    df = _candles()
    plain = render_chart(df, "TEST · 1H")
    with_levels = render_chart(
        df, "[LONG] TEST · 1H · #1", levels=_levels(float(df["close"].iloc[-1]))
    )
    for png in (plain, with_levels):
        assert png.startswith(PNG) and len(png) > 20_000
    assert render_chart(df.tail(30), "ngắn").startswith(PNG)  # ít nến hơn EMA200 vẫn vẽ được


def test_close_levels_are_merged_into_one_label() -> None:
    labels = _level_labels(_levels(100.0))
    names = [lbl for _, lbl in labels]
    assert any(n.startswith("SL / Vô hiệu") for n in names)  # 98 và 98.05 sát nhau
    assert len(labels) == 4
