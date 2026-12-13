"""Ghép đa khung: chỉ dùng nến khung lớn đã đóng."""

import pandas as pd
import pytest

from app.indicators.mtf import merge_higher_tf


def _frame(freq: str, periods: int, start: str = "2025-01-01") -> pd.DataFrame:
    t = pd.date_range(start, periods=periods, freq=freq, tz="UTC")
    return pd.DataFrame({"open_time": t, "close": [float(i) for i in range(periods)]})


def test_1h_uses_only_closed_4h() -> None:
    h1 = _frame("1h", 16)
    h4 = _frame("4h", 4)  # 00:00, 04:00, 08:00, 12:00 — close = 0, 1, 2, 3
    m = merge_higher_tf(h1, h4, "1h", "4h", columns=["close"]).set_index(h1["open_time"].dt.hour)

    assert pd.isna(m.loc[0, "4h_close"])  # 00:00–01:00: chưa nến 4h nào đóng
    assert pd.isna(m.loc[2, "4h_close"])
    assert m.loc[3, "4h_close"] == 0  # nến 1h 03:00 đóng 04:00 = lúc nến 4h 00:00 đóng
    assert m.loc[6, "4h_close"] == 0  # 4h 04:00 còn chạy tới 08:00
    assert m.loc[7, "4h_close"] == 1
    assert m.loc[10, "4h_close"] == 1  # KHÔNG được thấy nến 4h 08:00
    assert m.loc[11, "4h_open_time"] == pd.Timestamp("2025-01-01T08:00Z")


def test_15m_from_1d() -> None:
    m15 = _frame("15min", 4 * 24 * 2)  # 2 ngày
    d1 = _frame("1D", 2)
    m = merge_higher_tf(m15, d1, "15m", "1d", columns=["close"])
    first_day = m[m["open_time"] < pd.Timestamp("2025-01-01T23:45Z")]
    assert first_day["1d_close"].isna().all()
    assert m.loc[m["open_time"] == pd.Timestamp("2025-01-01T23:45Z"), "1d_close"].item() == 0


def test_preserves_lower_rows_and_index() -> None:
    h1 = _frame("1h", 10)
    h1.index = range(100, 110)
    out = merge_higher_tf(h1, _frame("4h", 3), "1h", "4h")
    assert list(out.index) == list(h1.index)
    assert (out["close"] == h1["close"]).all()


def test_rejects_smaller_higher_tf() -> None:
    with pytest.raises(ValueError):
        merge_higher_tf(_frame("4h", 3), _frame("1h", 10), "4h", "1h")
