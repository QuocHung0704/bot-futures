"""Bộ mô phỏng lệnh và chỉ số backtest — dựng nến tay cho từng tình huống."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.config import CostsCfg, Settings
from app.storage.enums import Grade, Mode, Setup, Side
from app.strategies.base import Levels, SignalCandidate
from backtest.metrics import summarize, walk_forward_split
from backtest.simulator import Bars, simulate_trade

T0 = datetime(2025, 3, 3, 10, 0, tzinfo=UTC)  # thời điểm tín hiệu (nến trigger vừa đóng)


def _settings(**kw: object) -> Settings:
    """Không phí, không trượt giá, không funding → kiểm tra logic R thuần."""
    zero = CostsCfg(taker_pct=0, maker_pct=0, funding_pct_8h=0)
    return Settings(_env_file=None, costs=zero, **kw)


def _cand(side: Side = Side.LONG, mode: Mode = Mode.BALANCED) -> SignalCandidate:
    s = 1 if side is Side.LONG else -1
    # entry 100, SL 98 (1R = 2), TP 102/104/106, vùng entry 99.6–100.4, vô hiệu 98.5
    lv = Levels(
        entry_price=100.0, entry_low=99.6, entry_high=100.4,
        sl=100 - s * 2, tp1=100 + s * 2, tp2=100 + s * 4, tp3=100 + s * 6,
        invalidation_level=100 - s * 1.5, structure_level=100 - s * 1.5,
    )  # fmt: skip
    return SignalCandidate(
        symbol="TESTUSDT", side=side, setup=Setup.TREND_PULLBACK, mode=mode,
        signal_time=T0, expires_at=T0 + timedelta(hours=4), levels=lv, atr=2.0,
        risk_pct=1.0, score=80, grade=Grade.A,
    )  # fmt: skip


def _bars(
    ohlc: list[tuple[float, float, float, float]], start: datetime = T0, ema: float = 0.0
) -> Bars:
    """Nến 15m bắt đầu từ `start`; EMA 1H cố định (0 = không bao giờ cắt/trailing với LONG)."""
    n = len(ohlc)
    arr = np.array(ohlc, dtype="float64")
    t = pd.date_range(start, periods=n, freq="15min").as_unit("ns").asi8
    full = np.full(n, ema)
    return Bars(t=t, open=arr[:, 0], high=arr[:, 1], low=arr[:, 2], close=arr[:, 3],
                close_1h=arr[:, 3], ema_fast_1h=full, ema_mid_1h=full,
                swing_low_15m=np.full(n, np.nan), swing_high_15m=np.full(n, np.nan))  # fmt: skip


FLAT = (100.0, 100.3, 99.9, 100.1)


def test_stop_loss_is_minus_one_r() -> None:
    r = simulate_trade(_cand(), _bars([FLAT, (100, 100.2, 97.5, 98)]), _settings(), 0)
    assert r.state == "STOPPED" and r.result_r == pytest.approx(-1.0)
    assert r.fill_price == 100.0  # khớp ở giá mở (trong vùng entry)


def test_tp1_then_breakeven_is_a_win() -> None:
    bars = _bars([FLAT, (100, 102.2, 99.8, 101.5), (101.5, 101.6, 99.9, 100)])
    r = simulate_trade(_cand(), bars, _settings(), 0)
    # 40% chốt ở +1R, 60% còn lại về hoà vốn → +0.4R, vẫn là lệnh thắng
    assert r.tp1_hit and r.state == "STOPPED" and r.result_r == pytest.approx(0.4)


def test_full_ladder_tp1_tp2_tp3() -> None:
    bars = _bars(
        [FLAT, (100, 102.5, 99.9, 102), (102, 104.5, 101.8, 104), (104, 106.5, 103.9, 106)]
    )
    r = simulate_trade(_cand(), bars, _settings(), 0)
    assert r.state == "CLOSED" and r.tp2_hit
    assert r.result_r == pytest.approx(0.4 * 1 + 0.3 * 2 + 0.3 * 3)


def test_same_candle_sl_and_tp_assumes_sl_first() -> None:
    bars = _bars([FLAT, (100, 102.5, 97.5, 101)])  # chạm cả TP1 và SL
    r = simulate_trade(_cand(), bars, _settings(), 0)
    assert r.state == "STOPPED" and not r.tp1_hit and r.result_r == pytest.approx(-1.0)


def test_gap_through_stop_fills_at_open() -> None:
    bars = _bars([FLAT, (97.0, 97.5, 96.5, 97)])  # mở cửa dưới SL 98
    r = simulate_trade(_cand(), bars, _settings(), 0)
    assert r.result_r == pytest.approx((97 - 100) / 2)


def test_short_mirrors_long() -> None:
    flat = (100.0, 100.1, 99.7, 99.9)
    bars = _bars([flat, (100, 100.2, 97.8, 98.5), (98.5, 100.1, 98.4, 100)])
    r = simulate_trade(_cand(Side.SHORT), bars, _settings(), 0)
    assert r.tp1_hit and r.result_r == pytest.approx(0.4)


def test_pending_expires_when_price_never_returns() -> None:
    above = [(101.0, 101.5, 100.6, 101.2)] * 20  # giá chạy lên, không về vùng entry
    r = simulate_trade(_cand(), _bars(above), _settings(), 0)
    assert r.state == "EXPIRED" and r.fill_time is None and r.result_r == 0


def test_gap_below_zone_fills_at_open() -> None:
    # Vùng entry nằm trên mức vô hiệu → giá luôn chạm vùng entry (khớp) trước khi có thể
    # đóng dưới mức vô hiệu; mở cửa dưới vùng thì khớp ở giá mở.
    r = simulate_trade(_cand(), _bars([(98.6, 98.8, 98.3, 98.5)]), _settings(), 0)
    assert r.fill_price == 98.6


def test_structure_cut_on_1h_close_below_ema_mid() -> None:
    # Nến 10:45 đóng lúc 11:00 = đóng nến 1H; close_1h (= close) 99.5 < EMA giữa 100 → CẮT
    bars = _bars([FLAT, FLAT, FLAT, (100, 100.1, 99.4, 99.5)], ema=100.0)
    r = simulate_trade(_cand(), bars, _settings(), 0)
    assert r.state == "CUT" and r.result_r == pytest.approx((99.5 - 100) / 2)
    r2 = simulate_trade(_cand(), bars, _settings(backtest={"structure_exits": False}), 0)
    assert r2.state == "ACTIVE"  # tắt luật cắt → còn mở tới hết dữ liệu


def test_costs_reduce_r() -> None:
    bars = _bars([FLAT, (100, 100.2, 97.5, 98)])
    st = Settings(_env_file=None, costs=CostsCfg(taker_pct=0.05, funding_pct_8h=0))
    r = simulate_trade(_cand(), bars, st, slippage_pct=0.05)
    fill, exit_ = 100 * 1.0005, 98 * 0.9995
    expected = (exit_ - fill) / 2 - 0.0005 * (fill + exit_) / 2
    assert r.result_r == pytest.approx(expected)
    assert r.result_r < -1.0


def test_funding_counts_8h_marks() -> None:
    start = datetime(2025, 3, 3, 7, 30, tzinfo=UTC)  # qua mốc 08:00 và 16:00
    cand = _cand()
    cand = SignalCandidate(
        **{**cand.__dict__, "signal_time": start, "expires_at": start + timedelta(hours=4)}
    )
    bars = _bars([FLAT] * 40 + [(100, 100.2, 97.5, 98)], start=start)
    st = Settings(_env_file=None, costs=CostsCfg(taker_pct=0, funding_pct_8h=0.01))
    r = simulate_trade(cand, bars, st, 0)
    assert r.funding_r == pytest.approx(2 * 0.0001 * 100 / 2)


# --- Chỉ số ------------------------------------------------------------------
def _trades(rs: list[float]) -> pd.DataFrame:
    t = pd.date_range("2025-01-01", periods=len(rs), freq="1D", tz="UTC")
    return pd.DataFrame({"signal_time": t, "fill_time": t, "exit_time": t, "state": "CLOSED",
                         "result_r": rs, "tp1_hit": [r > 0 for r in rs]})  # fmt: skip


def test_summarize() -> None:
    s = summarize(_trades([1.0, -1.0, -1.0, 2.0, -0.5, 0.4]))
    assert s["trades"] == 6
    assert s["winrate"] == pytest.approx(0.5)
    assert s["expectancy_r"] == pytest.approx(0.9 / 6)
    assert s["profit_factor"] == pytest.approx(3.4 / 2.5)
    assert s["max_dd_r"] == pytest.approx(2.0)  # đỉnh 1 → đáy −1
    assert s["longest_losing_streak"] == 2


def test_summarize_counts_unfilled() -> None:
    df = _trades([1.0])
    df.loc[len(df)] = [df["signal_time"][0], None, None, "EXPIRED", 0.0, False]
    s = summarize(df)
    assert s["signals"] == 2 and s["trades"] == 1 and s["expired"] == 1


def test_walk_forward_split() -> None:
    df = _trades([1.0] * 10)
    parts = walk_forward_split(df, pd.Timestamp("2025-01-08", tz="UTC"))
    assert len(parts["in_sample"]) == 7 and len(parts["out_of_sample"]) == 3


def test_cut_below_15m_swing_formed_after_entry() -> None:
    # Swing low 99.5 (pivot ở nến 2, sau nến khớp 0) được xác nhận ở nến 2 + 3 = 5.
    bars = _bars([FLAT] * 8 + [(100, 100.1, 99.2, 99.3)], ema=99.8)
    sw = np.full(len(bars.t), np.nan)
    sw[5:] = 99.5
    bars.swing_low_15m = sw
    bars.close_1h = np.full(len(bars.t), 100.5)  # nến 1H chưa phá EMA giữa → chỉ luật (a)
    r = simulate_trade(_cand(), bars, _settings(), 0)
    assert r.state == "CUT" and r.result_r == pytest.approx((99.3 - 100) / 2)


def test_swing_before_entry_does_not_trigger_cut() -> None:
    # Swing xác nhận ở nến 3 có pivot ở nến 0 = nến khớp → không dùng để cắt.
    bars = _bars([FLAT] * 5 + [(100, 100.1, 99.2, 99.3)], ema=99.8)
    sw = np.full(len(bars.t), np.nan)
    sw[3:] = 99.9
    bars.swing_low_15m = sw
    bars.close_1h = np.full(len(bars.t), 100.5)
    r = simulate_trade(_cand(), bars, _settings(), 0)
    assert r.state == "ACTIVE"


# --- Chất lượng điểm vào ---------------------------------------------------------
def test_first_touch_targets_before_stop() -> None:
    from backtest.entry_quality import first_touch

    # entry 100, SL 98 (1R = 2): chạm 101 (+0.5R), 102 (+1R) rồi rơi về SL
    bars = _bars([(100, 101.1, 99.5, 101), (101, 102.1, 100.5, 101), (101, 101, 97.5, 98)])
    out = first_touch(bars, 0, 100.0, 98.0, Side.LONG, horizon_bars=10)
    assert (out["win_0.5r"], out["win_1r"], out["win_1.5r"]) == (1, 1, 0)
    assert out["stopped"] and out["mfe_r"] == pytest.approx(1.05)


def test_first_touch_same_candle_counts_as_loss_and_horizon() -> None:
    from backtest.entry_quality import first_touch

    both = _bars([(100, 102.5, 97.5, 100)])  # chạm +1R và SL cùng nến → thua
    assert first_touch(both, 0, 100.0, 98.0, Side.LONG, 10)["win_1r"] == 0
    slow = _bars([(100, 100.5, 99.5, 100)] * 5 + [(100, 103, 99.9, 102.5)])
    assert first_touch(slow, 0, 100.0, 98.0, Side.LONG, horizon_bars=5)["win_1r"] == 0
    assert first_touch(slow, 0, 100.0, 98.0, Side.LONG, horizon_bars=6)["win_1r"] == 1
    short = _bars([(100, 100.5, 97.9, 98)])
    assert first_touch(short, 0, 100.0, 102.0, Side.SHORT, 10)["win_1r"] == 1
