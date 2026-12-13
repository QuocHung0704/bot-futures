"""Bot Telegram: định dạng tin, hàng đợi gửi, lọc chat, cài đặt runtime."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramRetryAfter

from app import runtime_settings
from app.bot.app import AllowedChatMiddleware
from app.bot.formatter import PAPER_LINE, event_message, fp, price_decimals, signal_message
from app.bot.outbox import Outbox, Priority
from app.config import Settings
from app.signals.lifecycle import TradeEvent
from app.storage.enums import Grade, Mode, Setup, Side, SignalState
from app.strategies.base import Levels, SignalCandidate

T0 = datetime(2025, 3, 3, 3, 30, tzinfo=UTC)


def _cand(side: Side = Side.LONG) -> SignalCandidate:
    s = 1 if side is Side.LONG else -1
    lv = Levels(entry_price=142.45, entry_low=142.10, entry_high=142.80, sl=142.45 - s * 3.55,
                tp1=142.45 + s * 3.55, tp2=142.45 + s * 7.10, tp3=142.45 + s * 10.65,
                invalidation_level=139.50 if s > 0 else 145.4, structure_level=139.50)  # fmt: skip
    return SignalCandidate(
        symbol="SOLUSDT", side=side, setup=Setup.TREND_PULLBACK, mode=Mode.BALANCED,
        signal_time=T0, expires_at=T0 + timedelta(hours=4), levels=lv, atr=2.0, risk_pct=1.0,
        score=82, grade=Grade.A,
        reasons={"adx_4h": 28.0, "rsi_1h": 44.1, "pullback_ema": True, "trigger": "macd"},
    )  # fmt: skip


def test_price_decimals() -> None:
    assert price_decimals(142.45, tick=0.01) == 2
    assert price_decimals(0.3957, tick=0.00001) == 5
    assert price_decimals(47900.0) == 0 and price_decimals(1.234) == 4
    assert fp(3120.0, 1) == "3,120.0"


def test_signal_message_matches_spec_template() -> None:
    st = Settings(_env_file=None)
    text = signal_message(128, _cand(), st, 2)
    assert text.startswith(PAPER_LINE)  # paper mode mặc định bật
    assert "<b>[LONG] SOLUSDT</b> · Trend Pullback · 82 điểm (hạng A) · #128" in text
    assert "Entry: 142.10 – 142.80  (giữa vùng 142.45)" in text
    assert "SL:    138.90  (-2.49%, 1R = 3.55)" in text
    assert "TP1:   146.00  (1R)  chốt 40%, dời SL về hoà vốn" in text
    assert "TP3:   153.10  (3R)  trailing EMA34 1H" in text
    assert "Mức vô hiệu: nến 15m đóng dưới 139.50" in text
    assert "Rủi ro 1%: giá trị vị thế ≈ 0.40 × vốn" in text
    assert "(tới 14:30 03/03)" in text  # 07:30 UTC = 14:30 giờ VN


def test_signal_message_without_paper_and_short() -> None:
    st = Settings(_env_file=None, bot={"paper_mode": False})
    text = signal_message(5, _cand(Side.SHORT), st, 2)
    assert PAPER_LINE not in text and "[SHORT]" in text and "đóng trên 145.40" in text


def test_event_messages() -> None:
    ev = TradeEvent("cut", SignalState.ACTIVE, SignalState.CUT, 140.55)
    text = event_message(128, "SOLUSDT", "LONG", ev, -0.54, 2)
    assert "[CẮT LỆNH NGAY]" in text and "140.55" in text and "-0.54R" in text
    fill = TradeEvent("fill", SignalState.PENDING, SignalState.ACTIVE, 142.45)
    assert event_message(1, "SOLUSDT", "LONG", fill, None, 2).startswith("✅ Đã khớp entry 142.45")


# --- Outbox ------------------------------------------------------------------
async def test_outbox_priority_order_and_message_id() -> None:
    sent: list[str] = []
    ids: list[int] = []

    async def sender(text: str, reply_to: int | None, photo: bytes | None) -> int:
        sent.append(text)
        return len(sent)

    async def on_sent(mid: int) -> None:
        ids.append(mid)

    box = Outbox(sender, min_interval_s=0)
    box.put("info", Priority.INFO)
    box.put("signal", Priority.SIGNAL, on_sent=on_sent)
    box.put("cut", Priority.URGENT)
    box.put("info2", Priority.INFO)
    while not box.queue.empty():
        await box.send_one(box.queue.get_nowait())
    assert sent == ["cut", "signal", "info", "info2"]
    assert ids == [2]


async def test_outbox_retry_after_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(_: float) -> None: ...

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    calls = {"n": 0}

    async def flaky(text: str, reply_to: int | None, photo: bytes | None) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TelegramRetryAfter(method=None, message="Too Many Requests", retry_after=3)
        if calls["n"] == 2:
            raise RuntimeError("mạng lỗi")
        return 99

    box = Outbox(flaky, min_interval_s=0, max_attempts=3)
    box.put("x", Priority.SIGNAL)
    while not box.queue.empty():
        await box.send_one(box.queue.get_nowait())
    assert calls["n"] == 3 and box.sent == 1

    async def always_fail(text: str, reply_to: int | None, photo: bytes | None) -> int:
        raise RuntimeError("hỏng")

    box2 = Outbox(always_fail, min_interval_s=0, max_attempts=2)
    box2.put("y")
    while not box2.queue.empty():
        await box2.send_one(box2.queue.get_nowait())
    assert box2.sent == 0  # bỏ sau 2 lần


# --- Lọc chat ------------------------------------------------------------------
async def test_allowed_chat_middleware() -> None:
    mw = AllowedChatMiddleware(1745)
    handled: list[int] = []

    async def handler(event: object, data: dict) -> str:
        handled.append(event.chat.id)
        return "ok"

    assert await mw(handler, SimpleNamespace(chat=SimpleNamespace(id=1745)), {}) == "ok"
    assert await mw(handler, SimpleNamespace(chat=SimpleNamespace(id=999)), {}) is None
    assert (
        await AllowedChatMiddleware(None)(
            handler, SimpleNamespace(chat=SimpleNamespace(id=1745)), {}
        )
        is None
    )
    assert handled == [1745]


# --- Cài đặt runtime -----------------------------------------------------------
def test_runtime_settings_parse_and_apply() -> None:
    assert runtime_settings.parse_value("mode", "HIGH_WINRATE") == "high_winrate"
    assert runtime_settings.parse_value("risk_pct", "0.5%") == 0.5
    with pytest.raises(ValueError):
        runtime_settings.parse_value("risk_pct", "10")
    with pytest.raises(ValueError):
        runtime_settings.parse_value("min_score", "20")
    base = Settings(_env_file=None)
    s = runtime_settings.apply(base, {"mode": "high_winrate", "risk_pct": 0.5, "min_score": 85})
    assert s.mode is Mode.HIGH_WINRATE and s.risk.risk_pct == 0.5 and s.min_score == 85
    assert base.mode is Mode.BALANCED and base.risk.risk_pct == 1.0  # gốc không đổi
