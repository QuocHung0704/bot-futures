"""Mô phỏng vòng đời một lệnh trên nến 15m (hàm thuần, không I/O).

Quy ước (SPEC §6–§8, §14):
- Chỉ dùng nến SAU thời điểm tín hiệu (nến trigger đã đóng).
- PENDING: LONG đặt mua giới hạn ở cận trên vùng entry → khớp khi low ≤ entry_high, giá khớp
  = min(open, entry_high). Hết hạn sau `expiry_1h_candles` giờ; nến 15m đóng qua mức vô hiệu
  trước khi khớp → CANCELLED.
- Nến khớp lệnh chỉ xét SL (không biết giá chạm TP trước hay sau lúc khớp).
- Mỗi nến: xét SL TRƯỚC (nếu SL và TP cùng chạm trong một nến → coi như SL chạm trước), rồi
  TP1 → TP2 → TP3. Sau TP1 dời SL về hoà vốn (high_winrate: hoà vốn + phí), có hiệu lực từ
  nến sau. Sau TP2, phần còn lại thoát khi nến 1H đóng qua EMA nhanh 1H (trailing).
- Cắt lệnh khi phá cấu trúc (bật/tắt bằng backtest.structure_exits), trước TP2:
  (a) nến 15m đóng dưới đáy swing 15m gần nhất HÌNH THÀNH SAU khi khớp (fractal đã xác
      nhận, pivot nằm sau nến khớp) VÀ dưới EMA nhanh 1H; chưa có swing nào thì chưa áp dụng;
  (b) nến 1H đóng dưới EMA giữa 1H hoặc dưới swing tạo setup.
  (SHORT đối xứng. Chưa mô phỏng luật BTC phá đáy và tin vĩ mô.)
- Chi phí: phí taker cho mọi lần khớp, trượt giá bất lợi mỗi chiều, funding giả định
  `funding_pct_8h` mỗi mốc 00/08/16 UTC khi đang giữ lệnh.
- Kết quả theo R với 1R = |entry_price − SL| của kế hoạch.
"""

from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from app.config import Settings
from app.storage.enums import Mode, Side, SignalState
from app.strategies.base import SignalCandidate

NS_15M = 15 * 60 * 10**9
NS_1H = 60 * 60 * 10**9
NS_8H = 8 * NS_1H


@dataclass
class Bars:
    """Mảng numpy của context 15m (một cặp) để mô phỏng nhanh."""

    t: np.ndarray  # open_time, int64 ns UTC
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    close_1h: np.ndarray  # nến 1H đã đóng gần nhất
    ema_fast_1h: np.ndarray
    ema_mid_1h: np.ndarray
    swing_low_15m: np.ndarray | None = None  # swing 15m đã xác nhận (ffill)
    swing_high_15m: np.ndarray | None = None

    @classmethod
    def from_context(cls, ctx: pd.DataFrame) -> "Bars":
        f = lambda c: ctx[c].to_numpy(dtype="float64")  # noqa: E731
        return cls(
            t=ctx["open_time"].to_numpy(dtype="datetime64[ns]").astype("int64"),
            open=f("open"),
            high=f("high"),
            low=f("low"),
            close=f("close"),
            close_1h=f("1h_close"),
            ema_fast_1h=f("1h_ema_fast"),
            ema_mid_1h=f("1h_ema_mid"),
            swing_low_15m=f("swing_low_15m"),
            swing_high_15m=f("swing_high_15m"),
        )

    def index_after(self, when: datetime) -> int:
        """Vị trí nến đầu tiên mở lúc ≥ `when`."""
        return int(np.searchsorted(self.t, pd.Timestamp(when).value, side="left"))


@dataclass
class TradeResult:
    symbol: str
    side: str
    setup: str
    mode: str
    score: int
    grade: str
    signal_time: datetime
    state: str  # trạng thái cuối
    fill_time: datetime | None = None
    exit_time: datetime | None = None
    fill_price: float | None = None
    exit_price: float | None = None
    tp1_hit: bool = False
    tp2_hit: bool = False
    gross_r: float = 0.0
    fees_r: float = 0.0
    funding_r: float = 0.0
    result_r: float = 0.0
    risk_atr: float = 0.0  # khoảng SL theo ATR(1H)
    exits: list[tuple[float, float]] = field(default_factory=list)  # (tỉ lệ, giá)

    @property
    def filled(self) -> bool:
        return self.fill_time is not None


def _ts(ns: int) -> datetime:
    return pd.Timestamp(ns, tz="UTC").to_pydatetime()


def _funding_count(fill_ns: int, exit_ns: int) -> int:
    """Số mốc funding (00/08/16 UTC) trong (fill, exit]."""
    return int(exit_ns // NS_8H - fill_ns // NS_8H)


def simulate_trade(
    c: SignalCandidate, bars: Bars, settings: Settings, slippage_pct: float
) -> TradeResult:
    s = 1 if c.side is Side.LONG else -1
    L = c.levels
    risk = L.risk
    slip = slippage_pct / 100
    taker = settings.costs.taker_pct / 100
    tp = settings.tp_profile
    res = TradeResult(
        symbol=c.symbol,
        side=c.side.value,
        setup=c.setup.value,
        mode=c.mode.value,
        score=c.score,
        grade=c.grade.value,
        signal_time=c.signal_time,
        state=SignalState.PENDING.value,
        risk_atr=risk / c.atr if c.atr else 0.0,
    )
    n = len(bars.t)
    i = bars.index_after(c.signal_time)
    expiry_ns = pd.Timestamp(c.expires_at).value

    # --- PENDING -------------------------------------------------------------
    fill_px = None
    while i < n and bars.t[i] < expiry_ns:
        o, h, lo, cl = bars.open[i], bars.high[i], bars.low[i], bars.close[i]
        if s > 0 and lo <= L.entry_high:
            fill_px = min(o, L.entry_high)
        elif s < 0 and h >= L.entry_low:
            fill_px = max(o, L.entry_low)
        if fill_px is not None:
            break
        if s * (cl - L.invalidation_level) < 0:
            res.state = SignalState.CANCELLED.value
            res.exit_time = _ts(bars.t[i] + NS_15M)
            return res
        i += 1
    if fill_px is None:
        res.state = SignalState.EXPIRED.value if i < n else SignalState.PENDING.value
        res.exit_time = c.expires_at
        return res

    fill = fill_px * (1 + s * slip)  # trượt giá bất lợi
    fill_idx = i
    res.fill_time = _ts(bars.t[i])
    res.fill_price = fill
    res.state = SignalState.ACTIVE.value

    # --- ACTIVE --------------------------------------------------------------
    stop = L.sl
    stage = 0  # 0: chưa TP1, 1: đã TP1, 2: đã TP2
    remaining = 1.0
    # Đáy (LONG) / đỉnh (SHORT) swing 15m gần nhất có pivot nằm SAU nến khớp
    swings = bars.swing_low_15m if s > 0 else bars.swing_high_15m
    k = settings.indicators.swing_fractal
    recent_swing = np.nan
    exit_idx = n - 1

    def close_part(frac: float, price: float) -> None:
        nonlocal remaining
        frac = min(frac, remaining)
        if frac > 1e-12:
            res.exits.append((frac, price * (1 - s * slip)))
            remaining -= frac

    for i in range(fill_idx, n):
        o, h, lo, cl = bars.open[i], bars.high[i], bars.low[i], bars.close[i]
        adverse, favorable = (lo, h) if s > 0 else (h, lo)

        # 1) Stop loss / hoà vốn trước
        if s * (adverse - stop) <= 0:
            px = min(o, stop) if s > 0 else max(o, stop)  # mở cửa vượt SL → khớp ở giá mở
            close_part(remaining, px)
            res.state = SignalState.STOPPED.value
            exit_idx = i
            break
        if i == fill_idx:
            continue
        # Swing mới xác nhận ở nến i có pivot tại i − k; chỉ tính nếu pivot sau nến khớp
        if (
            swings is not None
            and i - k > fill_idx
            and swings[i] == swings[i]
            and (swings[i] != swings[i - 1])
        ):
            recent_swing = swings[i]

        # 2) Chốt lời theo bậc
        if stage == 0 and s * (favorable - L.tp1) >= 0:
            close_part(tp.tp1_close, L.tp1)
            res.tp1_hit = True
            stage = 1
            be_fee = 2 * taker * fill if settings.mode is Mode.HIGH_WINRATE else 0.0
            stop = fill + s * be_fee
        if stage == 1 and s * (favorable - L.tp2) >= 0:
            close_part(tp.tp2_close or 0.0, L.tp2)
            res.tp2_hit = True
            stage = 2
        if stage == 2 and L.tp3 is not None and s * (favorable - L.tp3) >= 0:
            close_part(remaining, L.tp3)
            res.state = SignalState.CLOSED.value
            exit_idx = i
            break
        if remaining <= 1e-12:
            res.state = SignalState.CLOSED.value
            exit_idx = i
            break

        # 3) Thoát theo giá đóng cửa
        hour_close = (bars.t[i] + NS_15M) % NS_1H == 0
        if stage == 2:
            if hour_close and s * (bars.close_1h[i] - bars.ema_fast_1h[i]) < 0:
                close_part(remaining, cl)
                res.state = SignalState.CLOSED.value
                exit_idx = i
                break
        elif settings.backtest.structure_exits:
            ex = settings.exits
            below_low = (
                ex.cut_15m_swing
                and s * (cl - recent_swing) < 0
                and s * (cl - bars.ema_fast_1h[i]) < 0
            )
            broke_1h = hour_close and (
                (ex.cut_1h_ema_mid and s * (bars.close_1h[i] - bars.ema_mid_1h[i]) < 0)
                or (ex.cut_1h_swing and s * (bars.close_1h[i] - L.structure_level) < 0)
            )
            if below_low or broke_1h:
                close_part(remaining, cl)
                res.state = SignalState.CUT.value
                exit_idx = i
                break
    else:
        close_part(remaining, bars.close[n - 1])  # hết dữ liệu: đóng ở giá cuối, vẫn ACTIVE

    # --- Kết quả theo R --------------------------------------------------------
    exit_ns = bars.t[exit_idx] + NS_15M
    res.exit_time = _ts(exit_ns)
    res.exit_price = res.exits[-1][1] if res.exits else None
    res.gross_r = sum(f * s * (px - fill) for f, px in res.exits) / risk
    res.fees_r = taker * (fill + sum(f * px for f, px in res.exits)) / risk
    n_funding = _funding_count(bars.t[fill_idx], exit_ns)
    res.funding_r = settings.costs.funding_pct_8h / 100 * fill * n_funding / risk
    res.result_r = res.gross_r - res.fees_r - res.funding_r
    return res
