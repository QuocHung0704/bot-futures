"""Giám sát hệ thống: cảnh báo khi mất WebSocket / không có nến mới, heartbeat cho Docker.

Mỗi sự cố chỉ cảnh báo MỘT lần, và báo khi đã hồi phục (không spam mỗi phút).
"""

import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from app.data.timeframes import utcnow

if TYPE_CHECKING:
    from app.live.runner import LiveApp

HEARTBEAT_NAME = "botfuturestrend.heartbeat"


def heartbeat_path(configured: str = "") -> Path:
    return Path(configured) if configured else Path(tempfile.gettempdir()) / HEARTBEAT_NAME


class Watchdog:
    def __init__(self, live: "LiveApp") -> None:
        self.live = live
        self.active: set[str] = set()  # sự cố đang diễn ra (đã cảnh báo)

    async def _toggle(self, key: str, failing: bool, alert: str, recovered: str) -> None:
        if failing and key not in self.active:
            self.active.add(key)
            await self.live.notifier.system_alert(alert, urgent=True)
        elif not failing and key in self.active:
            self.active.discard(key)
            await self.live.notifier.system_alert(recovered)

    async def check(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        cfg = self.live.settings.live
        stream = self.live.stream
        down_since = getattr(stream, "disconnected_since", None) if stream else None
        ws_down = bool(
            stream
            and not stream.connected
            and down_since is not None
            and now - down_since > timedelta(seconds=cfg.alert_ws_down_s)
        )
        await self._toggle(
            "ws", ws_down,
            f"Mất kết nối WebSocket Binance hơn {cfg.alert_ws_down_s / 60:.0f} phút — "
            "không nhận được nến và giá, lệnh đang mở KHÔNG được theo dõi",
            "WebSocket đã kết nối lại, đã bù nến thiếu",
        )  # fmt: skip
        stale = self.live.market.staleness(now)
        too_old = stale is not None and stale > pd.Timedelta(minutes=cfg.alert_stale_candle_min)
        await self._toggle(
            "candles", too_old,
            f"Không có nến 15m mới trong {0 if stale is None else stale.total_seconds() / 60:.0f} "
            "phút — signal engine không chạy",
            "Đã nhận nến 15m mới trở lại",
        )  # fmt: skip
        heartbeat_path(cfg.heartbeat_file).touch()
