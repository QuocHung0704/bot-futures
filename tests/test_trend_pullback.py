"""Setup Trend pullback: mức giá, bộ lọc, chấm điểm, và không nhìn trước tương lai."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.config import Settings
from app.data.timeframes import tf_delta
from app.scoring.filters import check_filters, cooldown_ok
from app.scoring.score import grade_for, score_signal
from app.storage.enums import Grade, Mode, Side, Timeframe
from app.strategies.base import position_size
from app.strategies.levels import compute_levels
from app.strategies.trend_pullback import build_context, evaluate


@pytest.fixture
def st() -> Settings:
    return Settings(_env_file=None)


@pytest.fixture
def st_hw() -> Settings:
    return Settings(_env_file=None, mode=Mode.HIGH_WINRATE)


# --- Mức giá -----------------------------------------------------------------
def test_levels_long_balanced(st: Settings) -> None:
    lv, why = compute_levels(Side.LONG, entry=100.0, swing=98.0, atr=2.0, settings=st)
    assert why is None and lv is not None
    assert lv.sl == pytest.approx(98.0 - 0.3 * 2)  # swing − 0.3 ATR
    r = 100 - lv.sl
    assert (lv.tp1, lv.tp2, lv.tp3) == pytest.approx((100 + r, 100 + 2 * r, 100 + 3 * r))
    assert (lv.entry_low, lv.entry_high) == pytest.approx((99.6, 100.4))  # ± 0.2 ATR
    assert lv.invalidation_level == 98.0


def test_levels_short_mirrors_long(st: Settings) -> None:
    lv, _ = compute_levels(Side.SHORT, entry=100.0, swing=102.0, atr=2.0, settings=st)
    assert lv is not None
    assert lv.sl == pytest.approx(102.6)
    assert lv.tp2 == pytest.approx(100 - 2 * 2.6)


def test_levels_high_winrate_min_sl_and_no_tp3(st_hw: Settings) -> None:
    lv, _ = compute_levels(Side.LONG, entry=100.0, swing=99.5, atr=2.0, settings=st_hw)
    assert lv is not None
    assert lv.risk == pytest.approx(4.0)  # tối thiểu 2 ATR
    assert lv.tp1 == pytest.approx(100 + 0.7 * 4) and lv.tp3 is None


def test_levels_reject(st: Settings) -> None:
    assert compute_levels(Side.LONG, 100.0, 93.0, 2.0, st)[0] is None  # SL > 3 ATR
    assert compute_levels(Side.LONG, 100.0, 101.0, 2.0, st)[0] is None  # đã phá swing
    assert compute_levels(Side.LONG, 100.0, float("nan"), 2.0, st)[0] is None


def test_position_size() -> None:
    # Vốn 10.000, rủi ro 1%, SL cách 2.5 → 40 coin (giá trị vị thế 4.000 = 0.4 × vốn)
    assert position_size(10_000, 1.0, 100.0, 97.5) == pytest.approx(40)


# --- Bộ lọc + điểm (dòng context dựng tay) --------------------------------------
def _row(**over: object) -> pd.Series:
    base = {
        "open_time": pd.Timestamp("2025-06-01T10:00Z"),
        "close": 100.0,
        "volume": 200.0,
        "vol_sma": 100.0,
        "4h_adx": 30.0,
        "4h_trend_long": True,
        "4h_aligned_long": True,
        "4h_slope_long": True,
        "1d_trend_long": True,
        "btc_4h_trend_long": True,
        "1h_pb_ema_long": True,
        "1h_pb_fib_long": True,
        "1h_structure_long": True,
        "1h_rsi_pb_long": True,
        "trig_macd_long": True,
        "trig_engulf_long": False,
        "1h_quiet_pullback": True,
        "btc_change_1h_pct": 0.1,
        "change_24h_pct": 3.0,
        "btc_change_24h_pct": 1.0,
        "change_4h_pct": 1.0,
        "1h_swing_high": np.nan,
        "4h_swing_high": np.nan,
        "oi_change_4h_pct": np.nan,
        "funding_rate": np.nan,
    }
    base.update(over)
    return pd.Series(base)


def _levels(st: Settings):  # noqa: ANN202
    return compute_levels(Side.LONG, 100.0, 98.0, 2.0, st)[0]


def test_filters_pass_and_fail(st: Settings, st_hw: Settings) -> None:
    lv = _levels(st)
    assert check_filters(_row(), Side.LONG, lv, st) == []
    assert any("ADX" in f for f in check_filters(_row(**{"4h_adx": 15.0}), Side.LONG, lv, st))
    assert any("BTC" in f for f in check_filters(_row(btc_change_1h_pct=-2.5), Side.LONG, lv, st))
    assert check_filters(_row(), Side.LONG, lv, st, in_news_blackout=True)
    # high_winrate đòi thêm 1D cùng hướng
    lv_hw = compute_levels(Side.LONG, 100.0, 98.0, 2.0, st_hw)[0]
    assert any(
        "1D" in f for f in check_filters(_row(**{"1d_trend_long": False}), Side.LONG, lv_hw, st_hw)
    )
    assert check_filters(_row(**{"1d_trend_long": False}), Side.LONG, lv, st) == []


def test_score_points_sum_to_100(st: Settings) -> None:
    p = st.scoring.points
    full = (
        p.trend_alignment + p.trend_ema_slope + p.trend_adx_strong
        + p.zone_ema + p.zone_fib + p.zone_structure
        + p.momentum_rsi + p.momentum_macd
        + p.volume_trigger_strong + p.volume_pullback_quiet
        + p.deriv_oi + p.deriv_funding_low
        + p.market_btc_trend + p.market_rel_strength
        + p.room_clear
    )  # fmt: skip
    assert full == 100
    assert st.scoring.derivatives_weight == 15


def test_score_perfect_with_and_without_derivatives(st: Settings) -> None:
    lv = _levels(st)
    with_deriv = _row(oi_change_4h_pct=2.0, funding_rate=0.00005)  # 0.005% < 0.01%
    score, b = score_signal(with_deriv, Side.LONG, lv, st)
    assert score == 100 and b["derivatives"] == 15
    score_bt, b_bt = score_signal(_row(), Side.LONG, lv, st)
    assert "derivatives" not in b_bt and score_bt == 100  # 85 × 100/85


def test_score_partial(st: Settings) -> None:
    lv = _levels(st)
    row = _row(
        **{"4h_adx": 22.0, "1h_pb_fib_long": False, "trig_macd_long": False,
           "trig_engulf_long": True, "volume": 120.0, "4h_swing_high": lv.tp1 + 0.1}
    )  # fmt: skip
    score, b = score_signal(row, Side.LONG, lv, st)
    assert b == {
        "trend": 8 + 4 + 4,  # ADX 20–25 → 4
        "zone": 8 + 6,  # không có fib
        "momentum": 7 + 4,  # chỉ engulfing
        "volume": 5 + 7,  # volume 1.2× SMA
        "market": 10,
        "room": 2,  # vật cản nằm sau TP1, trước TP2
    }
    assert score == round(sum(b.values()) * 100 / 85)


def test_grade(st: Settings) -> None:
    assert grade_for(85, st) is Grade.A
    assert grade_for(72, st) is Grade.B
    assert grade_for(69, st) is None


def test_cooldown(st: Settings) -> None:
    now = datetime(2025, 1, 1, 12, tzinfo=UTC)
    assert cooldown_ok(None, now, st)
    assert not cooldown_ok(now - timedelta(hours=3), now, st)
    assert cooldown_ok(now - timedelta(hours=4), now, st)


# --- Context: không nhìn trước tương lai ----------------------------------------
def _frames(days: int = 60, seed: int = 7, flow: bool = False) -> dict:
    """Nến 15m ngẫu nhiên có xu hướng, gộp lên 1h/4h/1d như sàn.

    `flow=True`: thêm taker_buy_volume, trade_count và funding mỗi 8h (khoá "funding").
    """
    rng = np.random.default_rng(seed)
    n = days * 96
    drift = np.sin(np.linspace(0, 6, n)) * 0.0008
    close = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.003, n)))
    open_ = np.r_[close[0], close[:-1]]
    wick = np.abs(rng.normal(0, 0.002, n)) * close
    m15 = pd.DataFrame(
        {
            "open_time": pd.date_range("2025-01-01", periods=n, freq="15min", tz="UTC"),
            "open": open_,
            "high": np.maximum(open_, close) + wick,
            "low": np.minimum(open_, close) - wick,
            "close": close,
            "volume": rng.lognormal(8, 0.4, n),
        }
    )
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    if flow:
        m15["taker_buy_volume"] = m15["volume"] * rng.uniform(0.3, 0.7, n)
        m15["trade_count"] = rng.integers(100, 1000, n).astype(float)
        agg |= {"taker_buy_volume": "sum", "trade_count": "sum"}
    out: dict = {Timeframe.M15: m15}
    for tf, rule in ((Timeframe.H1, "1h"), (Timeframe.H4, "4h"), (Timeframe.D1, "1D")):
        out[tf] = m15.set_index("open_time").resample(rule).agg(agg).reset_index()
    if flow:
        ft = pd.date_range("2025-01-01", periods=days * 3, freq="8h", tz="UTC")
        rates = rng.normal(0.0001, 0.0002, len(ft))
        out["funding"] = pd.DataFrame({"funding_time": ft, "funding_rate": rates})
    return out


def _closed_before(frames: dict[Timeframe, pd.DataFrame], t: pd.Timestamp) -> dict:
    """Mô phỏng live tại thời điểm t: chỉ có nến đã đóng."""
    out = {tf: df[df["open_time"] + tf_delta(tf) <= t].reset_index(drop=True)
           for tf, df in frames.items() if tf != "funding"}  # fmt: skip
    if "funding" in frames:
        f = frames["funding"]
        out["funding"] = f[f["funding_time"] <= t].reset_index(drop=True)
    return out


@pytest.mark.parametrize("cut_day", [25, 40, 59])
@pytest.mark.parametrize("flow", [False, True])
def test_context_has_no_look_ahead(st: Settings, cut_day: int, flow: bool) -> None:
    frames = _frames(flow=flow)
    full = build_context(frames, st)
    t = pd.Timestamp("2025-01-01T00:00Z") + pd.Timedelta(days=cut_day, hours=7, minutes=45)
    part = build_context(_closed_before(frames, t), st)
    expected = full[full["open_time"] + pd.Timedelta(minutes=15) <= t].reset_index(drop=True)
    pd.testing.assert_frame_equal(part, expected, check_dtype=False)


def test_evaluate_live_matches_backtest(st: Settings) -> None:
    """Tín hiệu live (chỉ xét nến vừa đóng) phải trùng tín hiệu backtest tại cùng thời điểm."""
    frames = _frames(days=60, seed=11)
    full = build_context(frames, st)
    signals = evaluate(full, "TESTUSDT", st)
    assert signals, "dữ liệu mẫu phải sinh ít nhất một tín hiệu"
    for sig in signals[:5]:
        live_ctx = build_context(_closed_before(frames, pd.Timestamp(sig.signal_time)), st)
        live = evaluate(live_ctx, "TESTUSDT", st, only_last=True)
        assert [(c.side, c.score, c.levels) for c in live if c.side is sig.side] == [
            (sig.side, sig.score, sig.levels)
        ]


def test_order_flow_features(st: Settings) -> None:
    from app.strategies.trend_pullback import funding_features, order_flow_delta

    df = pd.DataFrame(
        {"volume": [10.0, 10.0, 10.0, 10.0], "taker_buy_volume": [10.0, 5.0, 0.0, 5.0]}
    )
    d = order_flow_delta(df, 2)
    # nến 0–1: mua 15, bán 5 → (15−5)/20 = 0.5; nến 1–2: mua 5, bán 15 → −0.5
    assert d.isna().iloc[0] and list(d.iloc[1:]) == pytest.approx([0.5, -0.5, -0.5])
    assert order_flow_delta(pd.DataFrame({"volume": [1.0, 2.0]}), 1).isna().all()
    ctx = build_context(_frames(days=20, flow=True), st)
    for col in ("flow_buy_ratio", "flow_delta_4h", "flow_delta_24h", "flow_trades_ratio",
                "1h_pb_delta", "funding_hist", "funding_z"):  # fmt: skip
        assert ctx[col].notna().iloc[-1], col
    assert ctx["flow_buy_ratio"].between(0, 1).all()
    assert funding_features(None).empty
