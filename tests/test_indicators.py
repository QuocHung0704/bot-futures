"""Test chỉ báo: so với công thức gốc viết tay, và kiểm tra không nhìn trước tương lai."""

import numpy as np
import pandas as pd
import pytest

from app.config import IndicatorsCfg
from app.indicators import core
from app.indicators.frame import add_indicators
from app.indicators.structure import engulfing, fib_zone, structure_intact, swing_levels
from app.storage.enums import Side


@pytest.fixture(scope="module")
def candles() -> pd.DataFrame:
    """600 nến 1h ngẫu nhiên nhưng cố định (random walk)."""
    rng = np.random.default_rng(42)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 600)))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, 0.006, 600)) * close
    return pd.DataFrame(
        {
            "open_time": pd.date_range("2025-01-01", periods=600, freq="1h", tz="UTC"),
            "open": open_,
            "high": np.maximum(open_, close) + spread,
            "low": np.minimum(open_, close) - spread,
            "close": close,
            "volume": rng.lognormal(10, 0.5, 600),
        }
    )


# --- Công thức tham chiếu viết tay (vòng lặp, đúng định nghĩa gốc) -------------
def ref_ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    out[n - 1] = x[:n].mean()  # seed = SMA n nến đầu
    k = 2 / (n + 1)
    for i in range(n, len(x)):
        out[i] = x[i] * k + out[i - 1] * (1 - k)
    return out


def ref_wilder(x: np.ndarray, n: int, start: int) -> np.ndarray:
    """Làm mượt Wilder: seed = trung bình n giá trị đầu từ `start`, sau đó (prev*(n-1)+x)/n."""
    out = np.full(len(x), np.nan)
    out[start + n - 1] = x[start : start + n].mean()
    for i in range(start + n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def ref_rsi(close: np.ndarray, n: int) -> np.ndarray:
    d = np.diff(close, prepend=np.nan)
    gain, loss = np.where(d > 0, d, 0.0), np.where(d < 0, -d, 0.0)
    ag, al = ref_wilder(gain, n, 1), ref_wilder(loss, n, 1)
    return 100 - 100 / (1 + ag / al)


def ref_atr(h: np.ndarray, low: np.ndarray, c: np.ndarray, n: int) -> np.ndarray:
    prev = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.vstack([h - low, np.abs(h - prev), np.abs(low - prev)]), axis=0)
    return ref_wilder(tr, n, 1)  # TA-Lib bỏ TR của nến đầu (chưa có close trước)


def test_ema_matches_reference(candles: pd.DataFrame) -> None:
    for n in (34, 89, 200):
        got = core.ema(candles["close"], n).to_numpy()
        np.testing.assert_allclose(got, ref_ema(candles["close"].to_numpy(), n), rtol=1e-10)


def test_rsi_matches_reference(candles: pd.DataFrame) -> None:
    got = core.rsi(candles["close"], 14).to_numpy()
    np.testing.assert_allclose(got, ref_rsi(candles["close"].to_numpy(), 14), rtol=1e-9)


def test_atr_matches_reference(candles: pd.DataFrame) -> None:
    h, low, c = (candles[k].to_numpy() for k in ("high", "low", "close"))
    got = core.atr(candles["high"], candles["low"], candles["close"], 14).to_numpy()
    np.testing.assert_allclose(got, ref_atr(h, low, c, 14), rtol=1e-9)


def test_macd_hist_is_macd_minus_signal(candles: pd.DataFrame) -> None:
    m = core.macd(candles["close"], 12, 26, 9).dropna()
    np.testing.assert_allclose(m["macd_hist"], m["macd"] - m["macd_signal"], atol=1e-12)
    # MACD = EMA12 − EMA26. TA-Lib seed EMA nhanh lệch để hai EMA bắt đầu cùng lúc, nên
    # chỉ khớp sau khi EMA đã hội tụ (bỏ 300 nến đầu).
    e12, e26 = core.ema(candles["close"], 12), core.ema(candles["close"], 26)
    late = m.index[m.index >= 300]
    np.testing.assert_allclose(m.loc[late, "macd"], (e12 - e26).loc[late], atol=1e-8)


def test_bollinger_and_volume_zscore(candles: pd.DataFrame) -> None:
    bb = core.bollinger(candles["close"], 20, 2.0)
    roll = candles["close"].rolling(20)
    np.testing.assert_allclose(bb["bb_mid"], roll.mean(), rtol=1e-9)
    np.testing.assert_allclose(bb["bb_upper"], roll.mean() + 2 * roll.std(ddof=0), rtol=1e-9)
    z = core.volume_zscore(candles["volume"], 20)
    v = candles["volume"].iloc[100 - 19 : 101]
    assert z.iloc[100] == pytest.approx((v.iloc[-1] - v.mean()) / v.std(ddof=0))


def test_adx_range(candles: pd.DataFrame) -> None:
    a = core.adx(candles["high"], candles["low"], candles["close"], 14).dropna()
    assert len(a) > 500 and a.between(0, 100).all()


# --- Không nhìn trước tương lai -----------------------------------------------
@pytest.mark.parametrize("cut", [250, 400, 599])
def test_no_look_ahead_all_indicators(candles: pd.DataFrame, cut: int) -> None:
    """Giá trị tại nến i chỉ phụ thuộc nến ≤ i: tính trên dữ liệu bị cắt phải y hệt."""
    full = add_indicators(candles, IndicatorsCfg())
    part = add_indicators(candles.iloc[:cut], IndicatorsCfg())
    pd.testing.assert_frame_equal(part, full.iloc[:cut], rtol=1e-9)


# --- Cấu trúc giá ------------------------------------------------------------
def _series(values: list[float]) -> pd.Series:
    return pd.Series(values, dtype="float64")


def test_swing_confirmed_only_after_k_bars() -> None:
    high = _series([1, 2, 3, 9, 3, 2, 1, 2, 3, 4])  # đỉnh 9 tại nến 3
    low = high - 0.5
    sw = swing_levels(high, low, k=3)
    assert sw["swing_high"].iloc[:6].isna().all()  # nến 3..5 chưa xác nhận được
    assert sw["swing_high"].iloc[6] == 9  # xác nhận ở nến 3 + 3 = 6
    assert (sw["swing_high"].iloc[6:] == 9).all()


def test_structure_hh_hl() -> None:
    # Hai đỉnh tăng dần (10 → 12) và hai đáy tăng dần (5 → 7) → cấu trúc tăng còn nguyên.
    high = _series([8, 9, 10, 9, 8, 7, 8, 9, 10, 11, 12, 11, 10, 9, 10, 11, 12])
    low = _series([6, 7, 8, 7, 6, 5, 6, 7, 8, 9, 10, 9, 8, 7, 8, 9, 10])
    sw = swing_levels(high, low, k=2)
    last = sw.iloc[-1]
    assert (last["prev_swing_high"], last["swing_high"]) == (10, 12)
    assert (last["prev_swing_low"], last["swing_low"]) == (5, 7)
    assert structure_intact(sw, Side.LONG).iloc[-1]
    assert not structure_intact(sw, Side.SHORT).iloc[-1]


def test_fib_zone_long_and_short() -> None:
    assert fib_zone(100.0, 200.0, Side.LONG) == pytest.approx((138.2, 150.0))
    assert fib_zone(100.0, 200.0, Side.SHORT) == pytest.approx((150.0, 161.8))


def test_engulfing() -> None:
    open_ = _series([10, 10.5, 9.0])
    close = _series([10.5, 9.8, 10.8])
    # Nến 1 đỏ bao trùm thân nến 0 xanh → nhấn chìm giảm; nến 2 xanh bao trùm nến 1 → tăng.
    assert list(engulfing(open_, close, Side.LONG)) == [False, False, True]
    assert list(engulfing(open_, close, Side.SHORT)) == [False, True, False]
