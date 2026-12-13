"""Hàng đợi gửi tin Telegram có ưu tiên (SPEC §8, §11).

- Ưu tiên: URGENT ([CẮT LỆNH NGAY], [HỦY LỆNH]) > SIGNAL > INFO; cùng mức thì theo thứ tự vào.
- ~1 tin/giây; bị Telegram giới hạn (429) thì chờ `retry_after` rồi gửi lại.
- Reply vào tin tín hiệu gốc: tra `signals.telegram_message_id` lúc gửi; gửi xong tin tín hiệu
  thì lưu message_id vào DB (`on_sent`).
"""

import asyncio
import contextlib
import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import IntEnum

from aiogram.exceptions import TelegramRetryAfter
from loguru import logger

from app.bot import formatter
from app.config import Settings
from app.signals import service
from app.signals.lifecycle import TradeEvent
from app.storage.db import session_scope
from app.storage.models import Signal
from app.strategies.base import SignalCandidate


class Priority(IntEnum):
    URGENT = 0
    SIGNAL = 1
    INFO = 2


@dataclass(order=True)
class OutMessage:
    priority: int
    seq: int
    text: str = field(compare=False)
    reply_to_signal: int | None = field(default=None, compare=False)
    photo: bytes | None = field(default=None, compare=False)
    on_sent: Callable[[int], Awaitable[None]] | None = field(default=None, compare=False)
    attempts: int = field(default=0, compare=False)


# sender(text, reply_to_message_id, photo) -> message_id
Sender = Callable[[str, int | None, bytes | None], Awaitable[int]]


class Outbox:
    def __init__(self, sender: Sender, min_interval_s: float = 1.0, max_attempts: int = 3) -> None:
        self.sender = sender
        self.min_interval_s = min_interval_s
        self.max_attempts = max_attempts
        self.queue: asyncio.PriorityQueue[OutMessage] = asyncio.PriorityQueue()
        self._seq = itertools.count()
        self._task: asyncio.Task | None = None
        self.sent = 0

    def put(
        self,
        text: str,
        priority: Priority = Priority.INFO,
        reply_to_signal: int | None = None,
        photo: bytes | None = None,
        on_sent: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        self.queue.put_nowait(
            OutMessage(int(priority), next(self._seq), text, reply_to_signal, photo, on_sent)
        )

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="telegram-outbox")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _reply_target(self, signal_id: int | None) -> int | None:
        if signal_id is None:
            return None
        async with session_scope() as s:
            sig = await s.get(Signal, signal_id)
            return sig.telegram_message_id if sig else None

    async def send_one(self, msg: OutMessage) -> None:
        """Gửi một tin (tách riêng để test). Lỗi tạm thời → xếp lại hàng đợi."""
        try:
            reply_to = await self._reply_target(msg.reply_to_signal)
            message_id = await self.sender(msg.text, reply_to, msg.photo)
            self.sent += 1
            if msg.on_sent:
                await msg.on_sent(message_id)
        except TelegramRetryAfter as e:
            logger.warning("Telegram giới hạn tốc độ, chờ {}s", e.retry_after)
            await asyncio.sleep(e.retry_after)
            self.queue.put_nowait(msg)
        except Exception as e:  # noqa: BLE001
            msg.attempts += 1
            if msg.attempts < self.max_attempts:
                logger.warning("Gửi Telegram lỗi ({}), thử lại: {}", msg.attempts, e)
                await asyncio.sleep(2**msg.attempts)
                self.queue.put_nowait(msg)
            else:
                logger.error("Bỏ tin sau {} lần lỗi: {}", msg.attempts, e)

    async def _run(self) -> None:
        while True:
            msg = await self.queue.get()
            await self.send_one(msg)
            await asyncio.sleep(self.min_interval_s)


class TelegramNotifier:
    """Notifier gửi qua Outbox. `decimals_fn(symbol, price)` → số chữ số thập phân của giá."""

    def __init__(
        self, outbox: Outbox, settings_fn: Callable[[], Settings],
        decimals_fn: Callable[[str, float], int],
    ) -> None:  # fmt: skip
        self.outbox = outbox
        self.settings_fn = settings_fn
        self.decimals_fn = decimals_fn
        self.chart_fn: Callable[[int, SignalCandidate], Awaitable[bytes | None]] | None = None

    async def signal_created(self, signal_id: int, c: SignalCandidate) -> None:
        d = self.decimals_fn(c.symbol, c.levels.entry_price)
        text = formatter.signal_message(signal_id, c, self.settings_fn(), d)
        photo = await self.chart_fn(signal_id, c) if self.chart_fn else None

        async def save_id(message_id: int) -> None:
            async with session_scope() as s:
                await service.set_message_id(s, signal_id, message_id)

        self.outbox.put(text, Priority.SIGNAL, photo=photo, on_sent=save_id)

    async def signal_event(
        self, signal_id: int, symbol: str, side: str, ev: TradeEvent, r: float | None
    ) -> None:
        d = self.decimals_fn(symbol, ev.price)
        text = formatter.event_message(signal_id, symbol, side, ev, r, d)
        prio = Priority.URGENT if ev.kind in ("cut", "cancel") else Priority.SIGNAL
        self.outbox.put(text, prio, reply_to_signal=signal_id)

    async def system_alert(self, text: str, urgent: bool = False) -> None:
        prefix = "🚨 <b>Hệ thống</b>: " if urgent else "ℹ️ Hệ thống: "
        self.outbox.put(prefix + text, Priority.URGENT if urgent else Priority.INFO)

    async def report(self, text: str) -> None:
        self.outbox.put(text, Priority.INFO)
