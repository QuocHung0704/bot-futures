"""Mô phỏng vòng đời một lệnh trên nến 15m (hàm thuần, không I/O).

Logic vòng đời nằm ở `app/signals/lifecycle.py` (dùng chung với live); file này chỉ đưa
nến vào lõi đó và tính kết quả.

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
from app.signals.lifecycle import TradeState
from app.storage.enums import Side, SignalState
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
    """Chạy `TradeState` (lõi dùng chung với live) qua các nến 15m sau tín hiệu."""
    st = TradeState(c.side, c.levels, settings, c.expires_at, slippage_pct)
    res = TradeResult(
        symbol=c.symbol,
        side=c.side.value,
        setup=c.setup.value,
        mode=c.mode.value,
        score=c.score,
        grade=c.grade.value,
        signal_time=c.signal_time,
        state=SignalState.PENDING.value,
        risk_atr=c.levels.risk / c.atr if c.atr else 0.0,
    )
    n = len(bars.t)
    swings = bars.swing_low_15m if c.side is Side.LONG else bars.swing_high_15m
    k = settings.indicators.swing_fractal
    fill_idx: int | None = None
    exit_idx: int | None = None

    for i in range(bars.index_after(c.signal_time), n):
        close_ns = int(bars.t[i]) + NS_15M
        for ev in st.on_prices(bars.open[i], bars.high[i], bars.low[i], _ts(bars.t[i])):
            if ev.kind == "fill":
                fill_idx = i
        if not st.is_open:
            exit_idx = i
            break
        if fill_idx == i:
            continue  # nến khớp: chỉ xét SL
        new_swing = None
        if (
            fill_idx is not None
            and swings is not None
            and i - k > fill_idx
            and swings[i] == swings[i]
            and swings[i] != swings[i - 1]
        ):
            new_swing = float(swings[i])
        st.on_close_15m(bars.close[i], _ts(close_ns), bars.ema_fast_1h[i], new_swing)
        if st.is_open and fill_idx is not None and close_ns % NS_1H == 0:
            st.on_close_1h(bars.close_1h[i], bars.ema_fast_1h[i], bars.ema_mid_1h[i], bars.close[i])
        if not st.is_open:
            exit_idx = i
            break

    res.state = st.state.value
    res.tp1_hit, res.tp2_hit = st.stage >= 1, st.stage >= 2
    if fill_idx is None:
        if st.state is SignalState.CANCELLED and exit_idx is not None:
            res.exit_time = _ts(int(bars.t[exit_idx]) + NS_15M)
        else:
            res.exit_time = c.expires_at
        return res

    if exit_idx is None:  # hết dữ liệu: đóng ở giá cuối, giữ trạng thái đang mở
        st.close_all(bars.close[n - 1])
        exit_idx = n - 1
    exit_ns = int(bars.t[exit_idx]) + NS_15M
    res.fill_time = _ts(bars.t[fill_idx])
    res.fill_price = st.fill
    res.exit_time = _ts(exit_ns)
    res.exits = list(st.exits)
    res.exit_price = st.exits[-1][1] if st.exits else None
    res.gross_r, res.fees_r, res.funding_r = st.costs_r(
        _funding_count(int(bars.t[fill_idx]), exit_ns)
    )
    res.result_r = res.gross_r - res.fees_r - res.funding_r
    return res
