"""Lõi vòng đời một lệnh — DÙNG CHUNG cho backtest (theo nến) và live (theo mark price).

Quy ước (SPEC §6–§8, §14):
- PENDING: LONG mua giới hạn ở cận trên vùng entry → khớp khi giá ≤ entry_high, giá khớp
  = min(open, entry_high) (SHORT đối xứng). Hết hạn khi nến 15m đóng lúc ≥ expires_at;
  nến 15m đóng qua mức vô hiệu trước khi khớp → CANCELLED.
- Trong cùng lần gọi khớp lệnh chỉ xét SL (không biết giá chạm TP trước hay sau lúc khớp).
- Mỗi lần gọi `on_prices`: xét SL TRƯỚC, rồi TP1 → TP2 → TP3. Sau TP1 dời SL về hoà vốn
  (high_winrate: + phí), có hiệu lực từ lần gọi sau.
- Đóng nến 15m: cập nhật swing 15m sau khớp; cắt (a) nếu đóng qua swing đó và qua EMA nhanh 1H.
- Đóng nến 1H: trước TP2 cắt (b) nếu đóng qua EMA giữa 1H hoặc swing tạo setup; sau TP2 thoát
  phần còn lại khi đóng qua EMA nhanh 1H (trailing). Bật/tắt từng luật bằng `exits.*`.
- Giá khớp/thoát chịu trượt giá bất lợi `slippage_pct`; chi phí tính ở `costs_r`.
"""

from dataclasses import dataclass, field
from datetime import datetime

from app.config import Settings
from app.storage.enums import Mode, Side, SignalState
from app.strategies.base import Levels

S = SignalState


@dataclass(frozen=True)
class TradeEvent:
    """Một lần chuyển trạng thái / chốt một phần."""

    kind: str  # fill | tp1 | tp2 | tp3 | stop | cut | trail | expire | cancel
    from_state: SignalState
    to_state: SignalState
    price: float  # giá khớp/thoát (đã tính trượt giá); với expire/cancel là giá tham chiếu
    fraction: float = 0.0  # tỉ lệ vị thế đóng ở sự kiện này


@dataclass
class TradeState:
    side: Side
    levels: Levels
    settings: Settings
    expires_at: datetime
    slippage_pct: float = 0.0
    state: SignalState = S.PENDING
    stage: int = 0  # 0: chưa TP1, 1: đã TP1, 2: đã TP2
    fill: float | None = None
    stop: float = 0.0
    remaining: float = 1.0
    exits: list[tuple[float, float]] = field(default_factory=list)  # (tỉ lệ, giá)
    recent_swing: float | None = None  # swing 15m gần nhất có pivot SAU khi khớp

    def __post_init__(self) -> None:
        self.stop = self.levels.sl

    # --- tiện ích -----------------------------------------------------------
    @property
    def sign(self) -> int:
        return 1 if self.side is Side.LONG else -1

    @property
    def is_open(self) -> bool:
        return self.state in (S.PENDING, S.ACTIVE, S.TP1_HIT, S.TP2_HIT)

    @property
    def is_filled(self) -> bool:
        return self.fill is not None

    def _slip(self, price: float, entering: bool) -> float:
        k = self.slippage_pct / 100
        return price * (1 + self.sign * k) if entering else price * (1 - self.sign * k)

    def _close(self, frac: float, price: float, kind: str, to: SignalState) -> TradeEvent:
        frac = min(frac, self.remaining)
        px = self._slip(price, entering=False)
        if frac > 1e-12:
            self.exits.append((frac, px))
            self.remaining -= frac
        ev = TradeEvent(kind, self.state, to, px, frac)
        self.state = to
        return ev

    # --- giá trong nến / tick ------------------------------------------------
    def on_prices(
        self, open_: float, high: float, low: float, now: datetime | None = None
    ) -> list[TradeEvent]:
        """Xử lý một khoảng giá (nến: O/H/L; tick: O = H = L = giá)."""
        s, L = self.sign, self.levels
        events: list[TradeEvent] = []
        just_filled = False
        if self.state is S.PENDING:
            if now is not None and now >= self.expires_at:
                return events
            if s > 0 and low <= L.entry_high:
                px = min(open_, L.entry_high)
            elif s < 0 and high >= L.entry_low:
                px = max(open_, L.entry_low)
            else:
                return events
            self.fill = self._slip(px, entering=True)
            events.append(TradeEvent("fill", S.PENDING, S.ACTIVE, self.fill))
            self.state = S.ACTIVE
            just_filled = True
        if not self.is_open:
            return events

        adverse, favorable = (low, high) if s > 0 else (high, low)
        # 1) SL / hoà vốn trước
        if s * (adverse - self.stop) <= 0:
            px = min(open_, self.stop) if s > 0 else max(open_, self.stop)  # gap qua SL → giá mở
            events.append(self._close(self.remaining, px, "stop", S.STOPPED))
            return events
        if just_filled:
            return events

        # 2) Chốt lời theo bậc
        tp = self.settings.tp_profile
        if self.stage == 0 and s * (favorable - L.tp1) >= 0:
            events.append(self._close(tp.tp1_close, L.tp1, "tp1", S.TP1_HIT))
            self.stage = 1
            fee = self.settings.costs.taker_pct / 100
            be = 2 * fee * self.fill if self.settings.mode is Mode.HIGH_WINRATE else 0.0
            self.stop = self.fill + s * be
        if self.stage == 1 and s * (favorable - L.tp2) >= 0:
            events.append(self._close(tp.tp2_close or 0.0, L.tp2, "tp2", S.TP2_HIT))
            self.stage = 2
        if self.stage == 2 and L.tp3 is not None and s * (favorable - L.tp3) >= 0:
            events.append(self._close(self.remaining, L.tp3, "tp3", S.CLOSED))
        elif self.remaining <= 1e-12 and self.state is not S.CLOSED:
            self.state = S.CLOSED
        return events

    # --- đóng nến ------------------------------------------------------------
    def on_close_15m(
        self,
        close: float,
        close_time: datetime,
        ema_fast_1h: float,
        new_swing: float | None = None,
    ) -> list[TradeEvent]:
        """Nến 15m vừa đóng. `new_swing`: swing 15m vừa xác nhận có pivot SAU nến khớp."""
        s, L = self.sign, self.levels
        if self.state is S.PENDING:
            if s * (close - L.invalidation_level) < 0:
                ev = TradeEvent("cancel", S.PENDING, S.CANCELLED, close)
                self.state = S.CANCELLED
                return [ev]
            if close_time >= self.expires_at:
                ev = TradeEvent("expire", S.PENDING, S.EXPIRED, close)
                self.state = S.EXPIRED
                return [ev]
            return []
        if not self.is_open:
            return []
        if new_swing is not None and new_swing == new_swing:  # bỏ NaN
            self.recent_swing = new_swing
        if (
            self.stage < 2
            and self.settings.backtest.structure_exits
            and self.settings.exits.cut_15m_swing
            and self.recent_swing is not None
            and s * (close - self.recent_swing) < 0
            and s * (close - ema_fast_1h) < 0
        ):
            return [self._close(self.remaining, close, "cut", S.CUT)]
        return []

    def on_close_1h(
        self, close_1h: float, ema_fast_1h: float, ema_mid_1h: float, close_15m: float
    ) -> list[TradeEvent]:
        """Nến 1H vừa đóng (gọi sau on_close_15m của nến 15m cuối giờ). Thoát ở giá đóng 15m."""
        s, L = self.sign, self.levels
        if not self.is_open or self.state is S.PENDING:
            return []
        if self.stage == 2:
            if s * (close_1h - ema_fast_1h) < 0:
                return [self._close(self.remaining, close_15m, "trail", S.CLOSED)]
            return []
        ex = self.settings.exits
        if not self.settings.backtest.structure_exits:
            return []
        broke = (ex.cut_1h_ema_mid and s * (close_1h - ema_mid_1h) < 0) or (
            ex.cut_1h_swing and s * (close_1h - L.structure_level) < 0
        )
        if broke:
            return [self._close(self.remaining, close_15m, "cut", S.CUT)]
        return []

    def close_all(self, price: float) -> None:
        """Hết dữ liệu (backtest): đóng phần còn lại, giữ nguyên trạng thái."""
        frac = self.remaining
        if frac > 1e-12:
            self.exits.append((frac, self._slip(price, entering=False)))
            self.remaining = 0.0

    # --- kết quả -------------------------------------------------------------
    def current_r(self, price: float) -> float:
        """R hiện tại (chưa trừ phí) nếu đóng phần còn lại ở `price`."""
        if self.fill is None:
            return 0.0
        s, risk = self.sign, self.levels.risk
        done = sum(f * s * (px - self.fill) for f, px in self.exits)
        return (done + self.remaining * s * (price - self.fill)) / risk

    def costs_r(self, funding_marks: int = 0) -> tuple[float, float, float]:
        """(gross_r, fees_r, funding_r) theo các phần đã đóng."""
        if self.fill is None:
            return 0.0, 0.0, 0.0
        s, risk = self.sign, self.levels.risk
        c = self.settings.costs
        gross = sum(f * s * (px - self.fill) for f, px in self.exits) / risk
        fees = c.taker_pct / 100 * (self.fill + sum(f * px for f, px in self.exits)) / risk
        funding = c.funding_pct_8h / 100 * self.fill * funding_marks / risk
        return gross, fees, funding
