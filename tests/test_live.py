"""Thành phần chạy thật: parse WebSocket, gộp nến, state machine, vòng đời theo tick,
lưu DB tín hiệu/sự kiện, signal engine."""

import json
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from app.config import CostsCfg, Settings
from app.data.stream import ClosedKline, parse_message, stream_names
from app.live.market import aggregate
from app.signals import service
from app.signals.lifecycle import TradeState
from app.signals.state_machine import InvalidTransition, can_transition, check_transition
from app.storage.enums import Grade, Mode, Setup, Side, SignalState, Timeframe
from app.strategies.base import Levels, SignalCandidate

S = SignalState
T0 = datetime(2025, 3, 3, 10, 0, tzinfo=UTC)


# --- WebSocket ---------------------------------------------------------------
def _kline_msg(closed: bool) -> str:
    k = {
        "t": 1733011200000,
        "s": "BTCUSDT",
        "i": "15m",
        "o": "96475.2",
        "h": "96746.3",
        "l": "96313.0",
        "c": "96403.2",
        "v": "4201.075",
        "q": "405464385.148",
        "x": closed,
    }
    return json.dumps(
        {"stream": "btcusdt@kline_15m", "data": {"e": "kline", "s": "BTCUSDT", "k": k}}
    )


def test_parse_closed_and_open_kline() -> None:
    k = parse_message(_kline_msg(True))
    assert isinstance(k, ClosedKline)
    assert k.open_time == pd.Timestamp("2024-12-01T00:00Z") and k.close == 96403.2
    assert k.quote_volume == 405464385.148
    assert parse_message(_kline_msg(False)) is None  # nến đang chạy → bỏ qua


def test_parse_mark_prices_and_stream_names() -> None:
    msg = {"stream": "!markPrice@arr@1s", "data": [
        {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "47900.1"},
        {"e": "markPriceUpdate", "s": "ETHUSDT", "p": "1463.4"}]}  # fmt: skip
    assert parse_message(json.dumps(msg)) == {"BTCUSDT": 47900.1, "ETHUSDT": 1463.4}
    assert stream_names(["ETHUSDT", "BTCUSDT", "BTCUSDT"]) == [
        "btcusdt@kline_15m", "ethusdt@kline_15m", "!markPrice@arr@1s"]  # fmt: skip


# --- Gộp nến -----------------------------------------------------------------
def test_aggregate_matches_resample() -> None:
    t = pd.date_range("2025-01-01", periods=96 * 2, freq="15min", tz="UTC")
    m15 = pd.DataFrame({"open_time": t, "open": range(192), "high": [x + 2.0 for x in range(192)],
                        "low": [x - 1.0 for x in range(192)],
                        "close": [x + 0.5 for x in range(192)],
                        "volume": 1.0, "quote_volume": 10.0, "trade_count": 5.0,
                        "taker_buy_volume": 0.6})  # fmt: skip
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
           "quote_volume": "sum", "trade_count": "sum", "taker_buy_volume": "sum"}  # fmt: skip
    for tf, rule in ((Timeframe.H1, "1h"), (Timeframe.H4, "4h"), (Timeframe.D1, "1D")):
        ref = m15.set_index("open_time").resample(rule).agg(agg).iloc[1]
        got = aggregate(m15, tf, ref.name)
        assert got is not None
        assert [got[c] for c in agg] == pytest.approx([ref[c] for c in agg])
    assert aggregate(m15.iloc[:-1], Timeframe.D1, pd.Timestamp("2025-01-02", tz="UTC")) is None
    # Thiếu dòng tiền ở một nến 15m → nến khung lớn có dòng tiền NaN (không cộng thiếu)
    gap = m15.copy()
    gap.loc[5, "taker_buy_volume"] = float("nan")
    got = aggregate(gap, Timeframe.H1, pd.Timestamp("2025-01-01T01:00Z"))
    assert got is not None and got["taker_buy_volume"] != got["taker_buy_volume"]


# --- State machine -----------------------------------------------------------
def test_state_machine() -> None:
    assert can_transition(S.PENDING, S.ACTIVE)
    assert can_transition(S.TP1_HIT, S.STOPPED)
    assert not can_transition(S.PENDING, S.TP1_HIT)
    assert not can_transition(S.CLOSED, S.ACTIVE)
    with pytest.raises(InvalidTransition):
        check_transition(S.ACTIVE, S.CLOSED)


# --- Vòng đời theo tick (mark price) -------------------------------------------
def _levels(side: Side = Side.LONG) -> Levels:
    s = 1 if side is Side.LONG else -1
    return Levels(entry_price=100.0, entry_low=99.6, entry_high=100.4, sl=100 - s * 2,
                  tp1=100 + s * 2, tp2=100 + s * 4, tp3=100 + s * 6,
                  invalidation_level=100 - s * 1.5, structure_level=100 - s * 1.5)  # fmt: skip


def _st(settings: Settings | None = None) -> TradeState:
    st = settings or Settings(_env_file=None, costs=CostsCfg(taker_pct=0, funding_pct_8h=0))
    return TradeState(Side.LONG, _levels(), st, T0 + timedelta(hours=4))


def _tick(st: TradeState, p: float, t: datetime = T0) -> list[str]:
    return [e.kind for e in st.on_prices(p, p, p, t)]


def test_ticks_fill_tp1_then_breakeven() -> None:
    st = _st()
    assert _tick(st, 100.8) == []  # trên vùng entry → chưa khớp
    assert _tick(st, 100.3) == ["fill"] and st.fill == 100.3
    assert _tick(st, 102.4) == ["tp1"] and st.state is S.TP1_HIT and st.stop == 100.3
    assert _tick(st, 100.2) == ["stop"] and st.state is S.STOPPED
    gross, _, _ = st.costs_r()
    # Tick 100.2 xuyên qua SL hoà vốn 100.3 → khớp ở giá tick (như lệnh stop market)
    assert gross == pytest.approx(0.4 * (102 - 100.3) / 2 + 0.6 * (100.2 - 100.3) / 2)


def test_ticks_expire_and_cancel() -> None:
    st = _st()
    assert _tick(st, 100.1, T0 + timedelta(hours=5)) == []  # quá hạn → không khớp
    assert [e.kind for e in st.on_close_15m(100.9, T0 + timedelta(hours=4), 99.0)] == ["expire"]
    st2 = _st()
    assert [e.kind for e in st2.on_close_15m(98.4, T0 + timedelta(minutes=15), 99.0)] == ["cancel"]


def test_trailing_after_tp2() -> None:
    st = _st()
    _tick(st, 100.0)
    assert _tick(st, 104.5) == ["tp1", "tp2"] and st.state is S.TP2_HIT
    assert st.on_close_1h(103.0, 103.5, 101.0, 103.0)[0].kind == "trail"
    assert st.state is S.CLOSED and st.remaining == pytest.approx(0)


# --- DB: tín hiệu và sự kiện ------------------------------------------------------
def _cand(symbol: str = "TESTUSDT", t: datetime = T0) -> SignalCandidate:
    return SignalCandidate(
        symbol=symbol, side=Side.LONG, setup=Setup.TREND_PULLBACK, mode=Mode.BALANCED,
        signal_time=t, expires_at=t + timedelta(hours=4), levels=_levels(), atr=2.0,
        risk_pct=1.0, score=82, grade=Grade.A, score_breakdown={"trend": 20},
        reasons={"adx_4h": 30.0},
    )  # fmt: skip


@pytest.mark.db
async def test_service_lifecycle_and_restore(clean_db: str) -> None:
    from app.storage.db import get_engine, session_scope

    try:
        settings = Settings(_env_file=None, costs=CostsCfg(taker_pct=0, funding_pct_8h=0))
        async with session_scope() as s:
            sid = await service.create_signal(s, _cand())
            assert await service.is_blocked(s, "TESTUSDT", Side.LONG, T0, settings)
            assert not await service.is_blocked(s, "TESTUSDT", Side.SHORT, T0, settings)

        st = TradeState(Side.LONG, _levels(), settings, T0 + timedelta(hours=4))
        for p, when in ((100.0, T0 + timedelta(minutes=20)), (102.5, T0 + timedelta(hours=1))):
            for ev in st.on_prices(p, p, p, when):
                async with session_scope() as s:
                    await service.record_event(s, sid, ev, st, when)

        async with session_scope() as s:
            sig = (await service.open_signals(s))[0]
            events = await service.signal_events(s, sid)
            assert sig.state == "TP1_HIT" and sig.filled_at is not None and sig.tp1_hit_at
            assert float(sig.current_sl) == 100.0
            assert [e.to_state for e in events] == ["PENDING", "ACTIVE", "TP1_HIT"]
            restored = service.restore_trade(sig, events, settings, 0)
        assert (restored.fill, restored.stage, restored.stop) == (100.0, 1, 100.0)
        assert restored.remaining == pytest.approx(0.6)

        # Dính hoà vốn → STOPPED, ghi result_r, hết lệnh mở
        for ev in restored.on_prices(99.9, 99.9, 99.9, T0 + timedelta(hours=2)):
            async with session_scope() as s:
                await service.record_event(s, sid, ev, restored, T0 + timedelta(hours=2))
        async with session_scope() as s:
            assert await service.open_signals(s) == []
            last = (await service.signal_events(s, sid))[-1]
            # 40% chốt +1R; 60% thoát ở tick 99.9 (xuyên SL hoà vốn 100) → 0.4 − 0.03
            assert last.to_state == "STOPPED"
            assert float(last.r_at_event) == pytest.approx(0.37)
        with pytest.raises(InvalidTransition):
            async with session_scope() as s:
                await service.record_event(s, sid, st.on_prices(99, 99, 99, T0)[0], st, T0)
    finally:
        await get_engine().dispose()


# --- Signal engine ----------------------------------------------------------
class _Market:
    def __init__(self, frames: dict) -> None:
        self._f = frames

    def symbols(self) -> list[str]:
        return ["BTCUSDT", "TESTUSDT"]

    def frames(self, symbol: str) -> dict:
        return self._f


class _Collect:
    def __init__(self) -> None:
        self.created: list[int] = []

    async def signal_created(self, signal_id: int, c: SignalCandidate) -> None:
        self.created.append(signal_id)

    async def signal_event(self, *a: object) -> None: ...

    async def system_alert(self, text: str, urgent: bool = False) -> None: ...


@pytest.mark.db
async def test_engine_creates_once_then_blocks(clean_db: str) -> None:
    from app.signals.engine import SignalEngine
    from app.signals.monitor import PositionMonitor
    from app.storage.db import get_engine
    from app.strategies.trend_pullback import build_context, evaluate
    from tests.test_trend_pullback import _closed_before, _frames

    try:
        settings = Settings(_env_file=None)
        frames = _frames(days=60, seed=11)
        sig = evaluate(build_context(frames, settings), "TESTUSDT", settings)[0]
        at = _closed_before(frames, pd.Timestamp(sig.signal_time))
        notifier = _Collect()
        monitor = PositionMonitor(settings, notifier)
        engine = SignalEngine(lambda: settings, _Market(at), monitor, notifier)
        engine.set_universe(["TESTUSDT"])
        t = pd.Timestamp(sig.signal_time)

        engine.paused = True
        assert await engine.run_period(t, ["TESTUSDT"]) == 0
        engine.paused = False
        assert await engine.run_period(t, ["TESTUSDT"]) == 1
        assert len(monitor.trades) == 1 and notifier.created
        assert await engine.run_period(t, ["TESTUSDT"]) == 0  # trùng → bị chặn
        engine.set_universe([])
        assert await engine.run_period(t, ["TESTUSDT"]) == 0  # ngoài universe
    finally:
        await get_engine().dispose()


async def test_stream_silence_watchdog_raises() -> None:
    """Kết nối mở nhưng im lặng (như URL stream cũ của Binance) → phải báo lỗi để kết nối lại."""
    import asyncio

    from app.data.stream import BinanceStream

    class SilentWS:
        async def recv(self) -> str:
            await asyncio.sleep(3600)
            return ""

    async def noop(_: object) -> None: ...

    stream = BinanceStream(["BTCUSDT"], noop, noop, silence_s=0.05)
    with pytest.raises(TimeoutError):
        await stream._consume(SilentWS())


async def test_stream_dispatches_closed_kline_and_marks() -> None:
    import asyncio

    from app.data.stream import BinanceStream

    mark = json.dumps({"data": [{"e": "markPriceUpdate", "s": "BTCUSDT", "p": "1.5"}]})
    msgs = [_kline_msg(False), _kline_msg(True), mark]

    class FakeWS:
        async def recv(self) -> str:
            if msgs:
                return msgs.pop(0)
            await asyncio.sleep(3600)
            return ""

    klines, marks = [], []

    async def on_k(k: object) -> None:
        klines.append(k)

    async def on_m(m: dict) -> None:
        marks.append(m)

    stream = BinanceStream(["BTCUSDT"], on_k, on_m, silence_s=0.05)
    with pytest.raises(TimeoutError):
        await stream._consume(FakeWS())
    assert len(klines) == 1 and marks == [{"BTCUSDT": 1.5}]
