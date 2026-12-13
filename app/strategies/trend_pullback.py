"""Setup Trend pullback (SPEC §4.1) — hàm thuần, dùng chung backtest và live.

Luật (LONG; SHORT đối xứng):
- 4H: close > EMA89, EMA89 > EMA200, ADX ≥ adx_min.
- 1H: trong N nến gần nhất giá hồi về vùng EMA34–EMA89 hoặc Fibonacci 0.5–0.618 của swing
  gần nhất, và RSI 1H hồi về 40–50 (SHORT: 50–60). Không vào nếu RSI 1H > 75 (SHORT: < 25).
- 15m trigger: MACD histogram chuyển dương, hoặc nến engulfing tăng.

Cách dùng:
    ctx = build_context(frames, settings, btc_frames)   # 1 dòng / nến 15m, đã ghép khung lớn
    candidates = evaluate(ctx, "SOLUSDT", settings)      # mọi tín hiệu trong ctx
    candidates = evaluate(ctx, "SOLUSDT", settings, only_last=True)  # live: nến vừa đóng
"""

from datetime import timedelta

import numpy as np
import pandas as pd

from app.config import Settings
from app.data.timeframes import tf_delta
from app.indicators.frame import add_indicators
from app.indicators.mtf import merge_higher_tf
from app.indicators.structure import engulfing, fib_zone, structure_intact
from app.scoring.filters import check_filters
from app.scoring.score import grade_for, score_signal
from app.storage.enums import Setup, Side, Timeframe
from app.strategies.base import SignalCandidate
from app.strategies.levels import compute_levels

SIDES = (Side.LONG, Side.SHORT)
TRIGGER_TF = Timeframe.M15


# --- Dòng tiền (taker buy volume) ---------------------------------------------------
def order_flow_delta(df: pd.DataFrame, window: int) -> pd.Series:
    """(Σ mua chủ động − Σ bán chủ động) / Σ volume trong `window` nến; −1 … +1.

    Bán chủ động = volume − taker_buy_volume. NaN nếu không có dữ liệu dòng tiền.
    """
    if "taker_buy_volume" not in df:
        return pd.Series(np.nan, index=df.index)
    delta = 2 * df["taker_buy_volume"] - df["volume"]
    vol = df["volume"].rolling(window, min_periods=window).sum()
    return delta.rolling(window, min_periods=window).sum() / vol.replace(0, np.nan)


def funding_features(funding: pd.DataFrame | None, z_window: int = 90) -> pd.DataFrame:
    """Funding đã chốt + z-score so với `z_window` kỳ trước (90 kỳ ≈ 30 ngày)."""
    cols = ["funding_time", "funding_hist", "funding_z"]
    if funding is None or funding.empty:
        return pd.DataFrame(columns=cols)
    f = funding.sort_values("funding_time").rename(columns={"funding_rate": "funding_hist"})
    roll = f["funding_hist"].rolling(z_window, min_periods=z_window // 3)
    f["funding_z"] = (f["funding_hist"] - roll.mean()) / roll.std().replace(0, np.nan)
    return f[cols]


# --- Đặc trưng từng khung (tính trên khung đó, trước khi ghép) -----------------
def _trend_cols(df: pd.DataFrame, slope_lookback: int) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    out["trend_long"] = (df["close"] > df["ema_mid"]) & (df["ema_mid"] > df["ema_slow"])
    out["trend_short"] = (df["close"] < df["ema_mid"]) & (df["ema_mid"] < df["ema_slow"])
    out["aligned_long"] = (df["ema_fast"] > df["ema_mid"]) & (df["ema_mid"] > df["ema_slow"])
    out["aligned_short"] = (df["ema_fast"] < df["ema_mid"]) & (df["ema_mid"] < df["ema_slow"])
    slope = df["ema_mid"] - df["ema_mid"].shift(slope_lookback)
    out["slope_long"], out["slope_short"] = slope > 0, slope < 0
    return out


def features_1h(df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Đặc trưng pullback trên khung 1H (mỗi cột chỉ dùng nến 1H đã đóng ≤ nến đó)."""
    cfg = settings.strategies.trend_pullback
    n = cfg.pullback_lookback_1h
    lo, hi = cfg.rsi_pullback
    out = pd.DataFrame(index=df.index)

    def any_n(cond: pd.Series) -> pd.Series:
        return cond.astype(float).rolling(n, min_periods=1).max() > 0

    up_ema, dn_ema = df["ema_fast"] > df["ema_mid"], df["ema_fast"] < df["ema_mid"]
    out["pb_ema_long"] = any_n(
        up_ema & (df["low"] <= df["ema_fast"]) & (df["close"] >= df["ema_mid"])
    )
    out["pb_ema_short"] = any_n(
        dn_ema & (df["high"] >= df["ema_fast"]) & (df["close"] <= df["ema_mid"])
    )
    fl_lo, fl_hi = fib_zone(
        df["swing_low"], df["swing_high"], Side.LONG, settings.indicators.fib_zone
    )
    fs_lo, fs_hi = fib_zone(
        df["swing_low"], df["swing_high"], Side.SHORT, settings.indicators.fib_zone
    )
    valid = df["swing_high"] > df["swing_low"]
    out["pb_fib_long"] = any_n(valid & (df["low"] <= fl_hi) & (df["close"] >= fl_lo))
    out["pb_fib_short"] = any_n(valid & (df["high"] >= fs_lo) & (df["close"] <= fs_hi))

    rsi_min = df["rsi"].rolling(n, min_periods=1).min()
    rsi_max = df["rsi"].rolling(n, min_periods=1).max()
    out["rsi_pb_long"] = rsi_min.between(lo, hi)
    out["rsi_pb_short"] = rsi_max.between(100 - hi, 100 - lo)
    out["rsi_block_long"] = df["rsi"] > cfg.rsi_block
    out["rsi_block_short"] = df["rsi"] < 100 - cfg.rsi_block

    out["quiet_pullback"] = df["volume"].rolling(n, min_periods=1).mean() < df["vol_sma"]
    # Dòng tiền trong nhịp pullback: (mua chủ động − bán chủ động) / volume, N nến 1H gần nhất
    out["pb_delta"] = order_flow_delta(df, n)
    out["structure_long"] = structure_intact(df, Side.LONG)
    out["structure_short"] = structure_intact(df, Side.SHORT)
    keep = ["open_time", "close", "rsi", "atr", "ema_fast", "ema_mid", "swing_high", "swing_low"]
    return df[keep].join(out)


def features_4h(df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    trend = _trend_cols(df, settings.strategies.trend_pullback.ema_slope_lookback_4h)
    cols = ["open_time", "close", "adx", "atr", "ema_fast", "ema_mid", "swing_high", "swing_low"]
    return df[cols].join(trend)


def features_1d(df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    trend = _trend_cols(df, settings.strategies.trend_pullback.ema_slope_lookback_4h)
    return df[["open_time"]].join(trend[["trend_long", "trend_short"]])


# --- Context 15m --------------------------------------------------------------
def build_context(
    frames: dict[Timeframe, pd.DataFrame],
    settings: Settings,
    btc_frames: dict[Timeframe, pd.DataFrame] | None = None,
    derivatives: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Một dòng cho mỗi nến 15m, kèm đặc trưng 1H/4H/1D (chỉ nến đã đóng) và BTC.

    `frames`/`btc_frames`: nến thô theo khung (cột open_time, open, high, low, close, volume).
    `derivatives` (tuỳ chọn, live): cột ts, open_interest_usd, funding_rate.
    Thiếu btc_frames (vd chính là BTC) → dùng chính frames.
    """
    ind = settings.indicators
    tp = settings.strategies.trend_pullback
    btc_frames = btc_frames or frames

    m15 = add_indicators(frames[Timeframe.M15], ind)
    ctx = m15[["open_time", "open", "high", "low", "close", "volume", "vol_sma", "macd_hist"]]
    ctx = ctx.copy()
    # Swing 15m đã xác nhận (dùng cho luật cắt lệnh "đáy/đỉnh 15m gần nhất sau entry")
    ctx["swing_low_15m"], ctx["swing_high_15m"] = m15["swing_low"], m15["swing_high"]
    # Đặc trưng 15m bổ sung (phân tích chất lượng vào lệnh)
    for col in ("rsi", "atr", "adx", "bb_width", "vol_z"):
        ctx[f"{col}_15m"] = m15[col]
    hist, prev = m15["macd_hist"], m15["macd_hist"].shift(1)
    ctx["trig_macd_long"] = (hist > 0) & (prev <= 0)
    ctx["trig_macd_short"] = (hist < 0) & (prev >= 0)
    ctx["trig_engulf_long"] = engulfing(m15["open"], m15["close"], Side.LONG)
    ctx["trig_engulf_short"] = engulfing(m15["open"], m15["close"], Side.SHORT)
    ctx["change_4h_pct"] = (m15["close"] / m15["close"].shift(16) - 1) * 100
    ctx["change_24h_pct"] = (m15["close"] / m15["close"].shift(tp.strength_lookback_15m) - 1) * 100
    # Dòng tiền 15m: tỉ lệ mua chủ động của nến trigger, delta 4h/24h, đột biến số lệnh
    if "taker_buy_volume" in m15:
        ctx["flow_buy_ratio"] = m15["taker_buy_volume"] / m15["volume"].replace(0, np.nan)
        tc = m15["trade_count"]
        ctx["flow_trades_ratio"] = tc / tc.rolling(96, min_periods=96).mean()
    else:
        ctx["flow_buy_ratio"] = ctx["flow_trades_ratio"] = np.nan
    ctx["flow_delta_4h"] = order_flow_delta(m15, 16)
    ctx["flow_delta_24h"] = order_flow_delta(m15, 96)

    h1 = features_1h(add_indicators(frames[Timeframe.H1], ind), settings)
    h4 = features_4h(add_indicators(frames[Timeframe.H4], ind), settings)
    ctx = merge_higher_tf(ctx, h1, TRIGGER_TF, Timeframe.H1, prefix="1h_")
    ctx = merge_higher_tf(ctx, h4, TRIGGER_TF, Timeframe.H4, prefix="4h_")
    if Timeframe.D1 in frames:
        d1 = features_1d(add_indicators(frames[Timeframe.D1], ind), settings)
        ctx = merge_higher_tf(ctx, d1, TRIGGER_TF, Timeframe.D1, prefix="1d_")
    else:
        ctx["1d_trend_long"] = ctx["1d_trend_short"] = np.nan

    # BTC: biến động 1h/24h theo nến 15m (cùng open_time) và xu hướng 4H
    btc15 = btc_frames[Timeframe.M15][["open_time", "close"]].copy()
    btc15["btc_change_1h_pct"] = (btc15["close"] / btc15["close"].shift(4) - 1) * 100
    btc15["btc_change_24h_pct"] = (
        btc15["close"] / btc15["close"].shift(tp.strength_lookback_15m) - 1
    ) * 100
    ctx = ctx.merge(btc15.drop(columns="close"), on="open_time", how="left")
    btc4 = features_4h(add_indicators(btc_frames[Timeframe.H4], ind), settings)
    ctx = merge_higher_tf(
        ctx, btc4[["open_time", "trend_long", "trend_short"]], TRIGGER_TF, Timeframe.H4,
        prefix="btc_4h_",
    )  # fmt: skip

    # Funding lịch sử (frames["funding"], nếu có): kỳ đã chốt gần nhất ≤ lúc nến đóng
    fund = funding_features(frames.get("funding"))  # type: ignore[call-overload]
    if fund.empty:
        ctx["funding_hist"] = ctx["funding_z"] = np.nan
    else:
        close_time = ctx["open_time"] + tf_delta(TRIGGER_TF)
        merged = pd.merge_asof(
            ctx.assign(_ct=close_time).sort_values("_ct"),
            fund.sort_values("funding_time"),
            left_on="_ct", right_on="funding_time", direction="backward",
        )  # fmt: skip
        merged.index = ctx.index
        ctx = merged.drop(columns=["_ct", "funding_time"])

    ctx["oi_change_4h_pct"] = np.nan
    ctx["funding_rate"] = np.nan
    if derivatives is not None and not derivatives.empty:
        ctx = _merge_derivatives(ctx, derivatives)
    return ctx


def _merge_derivatives(ctx: pd.DataFrame, deriv: pd.DataFrame) -> pd.DataFrame:
    d = deriv.sort_values("ts")[["ts", "open_interest_usd", "funding_rate"]].copy()
    d = d.astype({"open_interest_usd": "float64", "funding_rate": "float64"})
    prev = pd.merge_asof(
        d.assign(_t=d["ts"] - pd.Timedelta(hours=4))[["_t"]],
        d.rename(columns={"ts": "_t", "open_interest_usd": "_oi_prev"})[["_t", "_oi_prev"]],
        on="_t",
    )
    d["oi_change_4h_pct"] = (
        d["open_interest_usd"].to_numpy() / prev["_oi_prev"].to_numpy() - 1
    ) * 100
    close_time = ctx["open_time"] + tf_delta(TRIGGER_TF)
    merged = pd.merge_asof(
        ctx.drop(columns=["oi_change_4h_pct", "funding_rate"]).assign(_ct=close_time),
        d[["ts", "oi_change_4h_pct", "funding_rate"]],
        left_on="_ct",
        right_on="ts",
        direction="backward",
        tolerance=pd.Timedelta(minutes=15),
    )
    merged.index = ctx.index
    return merged.drop(columns=["_ct", "ts"])


# --- Điều kiện setup (vector hoá) ----------------------------------------------
def setup_mask(ctx: pd.DataFrame, side: Side, settings: Settings) -> pd.Series:
    cfg = settings.strategies.trend_pullback
    s = side.value.lower()
    sign = 1 if side is Side.LONG else -1

    def b(col: str) -> pd.Series:
        return ctx[col].fillna(False).astype(bool)

    trend = b(f"4h_trend_{s}") & (ctx["4h_adx"] >= settings.adx_min)
    ema_pb, fib_pb = b(f"1h_pb_ema_{s}"), b(f"1h_pb_fib_{s}")
    pullback = (ema_pb & fib_pb) if cfg.require_ema_and_fib else (ema_pb | fib_pb)
    rsi_ok = b(f"1h_rsi_pb_{s}") & ~ctx[f"1h_rsi_block_{s}"].fillna(True).astype(bool)
    trigger = b(f"trig_macd_{s}")
    if not cfg.macd_trigger_only:
        trigger |= b(f"trig_engulf_{s}")
    mask = trend & pullback & rsi_ok & trigger
    if cfg.require_1d_trend:
        mask &= b(f"1d_trend_{s}")
    if cfg.require_btc_trend:
        mask &= b(f"btc_4h_trend_{s}")
    if cfg.require_reclaim_ema_fast:
        mask &= sign * (ctx["close"] - ctx["1h_ema_fast"]) > 0
    return mask


def evaluate(
    ctx: pd.DataFrame,
    symbol: str,
    settings: Settings,
    only_last: bool = False,
    in_news_blackout: bool = False,
) -> list[SignalCandidate]:
    """Tín hiệu qua bộ lọc và đủ điểm tối thiểu. Không I/O."""
    rows = ctx.iloc[[-1]] if only_last else ctx
    out: list[SignalCandidate] = []
    for side in SIDES:
        mask = setup_mask(rows, side, settings)
        sw_col = "1h_swing_low" if side is Side.LONG else "1h_swing_high"
        for _, row in rows[mask].iterrows():
            levels, _reason = compute_levels(
                side, float(row["close"]), float(row[sw_col]), float(row["1h_atr"]), settings
            )
            if levels is None:
                continue
            if check_filters(row, side, levels, settings, in_news_blackout):
                continue
            score, breakdown = score_signal(row, side, levels, settings)
            grade = grade_for(score, settings)
            if grade is None or score < settings.min_score:
                continue
            signal_time = (row["open_time"] + tf_delta(TRIGGER_TF)).to_pydatetime()
            out.append(
                SignalCandidate(
                    symbol=symbol,
                    side=side,
                    setup=Setup.TREND_PULLBACK,
                    mode=settings.mode,
                    signal_time=signal_time,
                    expires_at=signal_time + timedelta(hours=settings.entry.expiry_1h_candles),
                    levels=levels,
                    atr=float(row["1h_atr"]),
                    risk_pct=settings.risk.risk_pct,
                    score=score,
                    grade=grade,
                    score_breakdown=breakdown,
                    reasons=_reasons(row, side),
                )
            )
    return sorted(out, key=lambda c: c.signal_time)


def _reasons(row: pd.Series, side: Side) -> dict[str, object]:
    s = side.value.lower()
    return {
        "adx_4h": round(float(row["4h_adx"]), 1),
        "rsi_1h": round(float(row["1h_rsi"]), 1),
        "pullback_ema": bool(row[f"1h_pb_ema_{s}"]),
        "pullback_fib": bool(row[f"1h_pb_fib_{s}"]),
        "trigger": "macd" if row[f"trig_macd_{s}"] else "engulfing",
        "btc_1h_pct": round(float(row["btc_change_1h_pct"]), 2),
    }
