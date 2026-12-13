"""Phân tích chất lượng điểm vào lệnh (không phụ thuộc cách đặt TP).

Với mỗi setup thô (đã qua điều kiện setup, CHƯA lọc/chấm điểm), lấy entry = giá đóng nến
trigger, SL = SL của strategy, rồi đo trong `--horizon` giờ: giá chạm +kR trước khi chạm SL
không (k = 0.5, 1, 1.5, 2). SL và mục tiêu cùng chạm trong một nến → tính là thua. Chưa trừ phí.

    python -m backtest.entry_quality                       # universe point-in-time
    python -m backtest.entry_quality --symbols BTCUSDT,ETHUSDT --set sl.min_atr.balanced=1.5

In ra winrate theo từng nhóm giá trị của mỗi đặc trưng, tách in-sample / out-of-sample, để
chọn bộ lọc nâng winrate ỔN ĐỊNH ở cả hai giai đoạn. Lưu dữ liệu ở backtest/results/.
"""

import argparse
import asyncio
import functools
import os
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from app.config import Settings, get_settings
from app.data.timeframes import tf_delta
from app.log import setup_logging
from app.scoring.filters import check_filters
from app.scoring.score import score_signal
from app.storage.db import get_engine
from app.storage.enums import Side, Timeframe
from app.strategies.levels import compute_levels
from app.strategies.trend_pullback import SIDES, build_context, setup_mask
from backtest.engine import run_backtest
from backtest.run import RESULTS, apply_overrides
from backtest.simulator import Bars

TARGETS = (0.5, 1.0, 1.5, 2.0)
BAR = tf_delta(Timeframe.M15)


def first_touch(
    bars: Bars, start: int, entry: float, sl: float, side: Side, horizon_bars: int
) -> dict[str, Any]:
    """Mục tiêu +kR nào chạm trước SL trong `horizon_bars` nến (hàm thuần)."""
    s = 1 if side is Side.LONG else -1
    risk = abs(entry - sl)
    hit = dict.fromkeys(TARGETS, 0)
    mfe = 0.0
    stopped = False
    end = min(len(bars.t), start + horizon_bars)
    for i in range(start, end):
        hi, lo = bars.high[i], bars.low[i]
        adverse = lo if s > 0 else hi
        if s * (adverse - sl) <= 0:
            stopped = True
            break
        mfe = max(mfe, s * ((hi if s > 0 else lo) - entry) / risk)
        for k in TARGETS:
            if not hit[k] and mfe >= k:
                hit[k] = 1
        if hit[TARGETS[-1]]:
            break
    out = {f"win_{k:g}r": hit[k] for k in TARGETS}
    return out | {"mfe_r": mfe, "stopped": stopped}


def _features(row: pd.Series, side: Side, levels: Any, settings: Settings) -> dict[str, Any]:
    s = side.value.lower()
    sign = 1 if side is Side.LONG else -1
    rng = row["high"] - row["low"]
    atr_1h = row["1h_atr"]
    return {
        "adx_4h": row["4h_adx"],
        "adx_15m": row["adx_15m"],
        "rsi_1h": row["1h_rsi"] if sign > 0 else 100 - row["1h_rsi"],  # quy về góc nhìn LONG
        "rsi_15m": row["rsi_15m"] if sign > 0 else 100 - row["rsi_15m"],
        "risk_atr": levels.risk / atr_1h,
        "dist_ema_fast_1h_atr": sign * (row["close"] - row["1h_ema_fast"]) / atr_1h,
        "dist_ema_mid_1h_atr": sign * (row["close"] - row["1h_ema_mid"]) / atr_1h,
        "dist_ema_mid_4h_atr": sign * (row["close"] - row["4h_ema_mid"]) / row["4h_atr"],
        "atr_ratio_15m_1h": row["atr_15m"] / atr_1h,
        "vol_ratio": row["volume"] / row["vol_sma"] if row["vol_sma"] else np.nan,
        "vol_z_15m": row["vol_z_15m"],
        "bb_width_15m": row["bb_width_15m"],
        "body_ratio": abs(row["close"] - row["open"]) / rng if rng else np.nan,
        "btc_1h_signed": sign * row["btc_change_1h_pct"],
        "chg_4h_signed": sign * row["change_4h_pct"],
        "rel_strength_24h": sign * (row["change_24h_pct"] - row["btc_change_24h_pct"]),
        "trig_macd": bool(row[f"trig_macd_{s}"]),
        "trig_engulf": bool(row[f"trig_engulf_{s}"]),
        "pb_ema": bool(row[f"1h_pb_ema_{s}"]),
        "pb_fib": bool(row[f"1h_pb_fib_{s}"]),
        "structure_1h": bool(row[f"1h_structure_{s}"]),
        "aligned_4h": bool(row[f"4h_aligned_{s}"]),
        "slope_4h": bool(row[f"4h_slope_{s}"]),
        "trend_1d": row[f"1d_trend_{s}"] is True or row[f"1d_trend_{s}"] == 1,
        "btc_trend": row[f"btc_4h_trend_{s}"] is True or row[f"btc_4h_trend_{s}"] == 1,
        "quiet_pullback": bool(row["1h_quiet_pullback"]),
        # Dòng tiền, đổi dấu theo hướng lệnh (+ = dòng tiền thuận hướng lệnh)
        "flow_buy_ratio": row["flow_buy_ratio"] if sign > 0 else 1 - row["flow_buy_ratio"],
        "flow_delta_4h": sign * row["flow_delta_4h"],
        "flow_delta_24h": sign * row["flow_delta_24h"],
        "flow_pb_delta": sign * row["1h_pb_delta"],
        "flow_trades_ratio": row["flow_trades_ratio"],
        # Funding: + = phe cùng hướng lệnh đang trả phí (đám đông đã nghiêng về hướng này)
        "funding_signed": sign * row["funding_hist"],
        "funding_z_signed": sign * row["funding_z"],
    }


def entry_quality_symbol(
    symbol: str,
    frames: dict[Timeframe, pd.DataFrame],
    btc_frames: dict[Timeframe, pd.DataFrame],
    settings: Settings,
    allowed_months: set[date] | None,
    start: datetime,
    end: datetime,
    horizon_hours: float = 24,
) -> list[dict]:
    """Mỗi setup thô một dòng: đặc trưng + kết quả chạm mục tiêu (chạy trong tiến trình con)."""
    ctx = build_context(frames, settings, btc_frames)
    bars = Bars.from_context(ctx)
    horizon = int(horizon_hours * 4)
    cooldown = timedelta(hours=settings.filters.cooldown_hours)
    rows: list[dict] = []
    for side in SIDES:
        sw_col = "1h_swing_low" if side is Side.LONG else "1h_swing_high"
        last: datetime | None = None
        for idx in np.flatnonzero(setup_mask(ctx, side, settings).to_numpy()):
            row = ctx.iloc[idx]
            t = (row["open_time"] + BAR).to_pydatetime()
            if not (start <= t < end):
                continue
            if allowed_months is not None and date(t.year, t.month, 1) not in allowed_months:
                continue
            if last is not None and t - last < cooldown:
                continue
            levels, _ = compute_levels(
                side, float(row["close"]), float(row[sw_col]), float(row["1h_atr"]), settings
            )
            if levels is None:
                continue
            last = t
            fails = check_filters(row, side, levels, settings)
            score, parts = score_signal(row, side, levels, settings)
            outcome = first_touch(bars, idx + 1, levels.entry_price, levels.sl, side, horizon)
            rows.append(
                {
                    "symbol": symbol,
                    "side": side.value,
                    "signal_time": t,
                    "hour": t.hour,
                    "passed_filters": not fails,
                    "score": score,
                }  # fmt: skip
                | {f"pts_{k}": v for k, v in parts.items()}
                | _features(row, side, levels, settings)
                | outcome
            )
    return rows


# --- Báo cáo -------------------------------------------------------------------
def _wr(df: pd.DataFrame, col: str) -> str:
    return f"{df[col].mean():6.1%} ({len(df):5d})" if len(df) else "     –  (    0)"


def report(data: pd.DataFrame, split: pd.Timestamp, target: str = "win_1r") -> None:
    is_ = data[data["signal_time"] < split]
    oos = data[data["signal_time"] >= split]
    print(f"\n=== Winrate tổng (in-sample | out-of-sample), chia lúc {split:%Y-%m-%d} ===")
    for col in [c for c in data.columns if c.startswith("win_")]:
        print(f"  {col:8s}: IS {_wr(is_, col)} | OOS {_wr(oos, col)}")

    print(f"\n=== Winrate {target} theo đặc trưng (nhóm theo phân vị in-sample) ===")
    skip = {"symbol", "signal_time", "mfe_r", "stopped"} | {c for c in data if c.startswith("win_")}
    lifts = []
    for col in [c for c in data.columns if c not in skip]:
        x = data[col]
        if x.dtype == bool or x.nunique() <= 3 or x.dtype == object:
            groups = {str(v): data[x == v] for v in sorted(x.dropna().unique(), key=str)}
        else:
            try:
                edges = np.unique(
                    np.nanquantile(is_[col].astype(float), [0, 0.2, 0.4, 0.6, 0.8, 1])
                )
            except (TypeError, ValueError):
                continue
            if len(edges) < 3:
                continue
            edges[0], edges[-1] = -np.inf, np.inf
            cats = pd.cut(x.astype(float), edges)
            groups = {str(c): data[cats == c] for c in cats.cat.categories}
        print(f"\n{col}")
        for name, g in groups.items():
            gi, go = g[g["signal_time"] < split], g[g["signal_time"] >= split]
            print(f"  {name:>22s}  IS {_wr(gi, target)} | OOS {_wr(go, target)}")
            if len(gi) >= 30 and len(go) >= 15:
                lifts.append((min(gi[target].mean() - is_[target].mean(),
                                  go[target].mean() - oos[target].mean()), col, name))  # fmt: skip
    print("\n=== Nhóm nâng winrate ỔN ĐỊNH (mức nâng nhỏ hơn giữa IS và OOS) ===")
    for lift, col, name in sorted(lifts, reverse=True)[:15]:
        print(f"  {lift:+6.1%}  {col} = {name}")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m backtest.entry_quality", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    p.add_argument("--from", dest="start")
    p.add_argument("--to", dest="end")
    p.add_argument("--symbols")
    p.add_argument("--horizon", type=float, default=24, help="giờ (mặc định 24)")
    p.add_argument("--set", action="append", metavar="KEY=VALUE")
    p.add_argument("--target", default="win_1r")
    p.add_argument("--only-passed", action="store_true", help="chỉ setup qua bộ lọc bắt buộc")
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    p.add_argument("--label", default="")
    args = p.parse_args()

    settings = apply_overrides(get_settings(), args.set or [])
    setup_logging(settings.log_level)
    start = date.fromisoformat(args.start) if args.start else settings.data.history_start
    end = date.fromisoformat(args.end) if args.end else datetime.now().date()
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None

    worker = functools.partial(_worker_with_horizon, horizon_hours=args.horizon)

    async def go() -> pd.DataFrame:
        try:
            return await run_backtest(settings, start, end, symbols, 0.0, args.workers, worker)
        finally:
            await get_engine().dispose()

    data = asyncio.run(go())
    if data.empty:
        print("Không có setup nào")
        return
    data["signal_time"] = pd.to_datetime(data["signal_time"], utc=True)
    if args.only_passed:
        data = data[data["passed_filters"]]
    s, e = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
    split = s + (e - s) * settings.backtest.walk_forward_split
    out = (
        RESULTS
        / f"{datetime.now():%Y%m%d-%H%M%S}_entry_quality{'_' + args.label if args.label else ''}"
    )
    out.mkdir(parents=True, exist_ok=True)
    data.to_csv(out / "setups.csv", index=False)
    report(data, split, args.target)
    print(f"\nĐã lưu: {out / 'setups.csv'}")


def _worker_with_horizon(
    symbol: str, frames: dict, btc_frames: dict, settings: Settings,
    allowed_months: set[date] | None, start: datetime, end: datetime, _slippage: float,
    horizon_hours: float = 24,
) -> list[dict]:  # fmt: skip
    return entry_quality_symbol(
        symbol, frames, btc_frames, settings, allowed_months, start, end, horizon_hours
    )


if __name__ == "__main__":
    main()
