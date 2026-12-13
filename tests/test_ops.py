"""Vận hành: watchdog cảnh báo, job lỗi được báo, heartbeat."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from app.config import Settings
from app.live.watchdog import Watchdog, heartbeat_path
from app.scheduler import _guard

NOW = datetime(2025, 3, 3, 10, 0, tzinfo=UTC)


class _Notifier:
    def __init__(self) -> None:
        self.alerts: list[tuple[str, bool]] = []

    async def system_alert(self, text: str, urgent: bool = False) -> None:
        self.alerts.append((text, urgent))


def _live(
    tmp_path: Path, connected: bool, down_for_s: float, stale_min: float | None
) -> SimpleNamespace:
    settings = Settings(_env_file=None, live={"heartbeat_file": str(tmp_path / "hb")})
    stream = SimpleNamespace(
        connected=connected,
        disconnected_since=None if connected else NOW - timedelta(seconds=down_for_s),
    )
    stale = None if stale_min is None else pd.Timedelta(minutes=stale_min)
    market = SimpleNamespace(staleness=lambda now=None: stale)
    return SimpleNamespace(settings=settings, stream=stream, market=market, notifier=_Notifier())


async def test_watchdog_alerts_once_and_on_recovery(tmp_path: Path) -> None:
    live = _live(tmp_path, connected=False, down_for_s=300, stale_min=25)
    wd = Watchdog(live)
    await wd.check(NOW)
    await wd.check(NOW + timedelta(minutes=1))  # vẫn lỗi → không cảnh báo lại
    assert len(live.notifier.alerts) == 2 and all(u for _, u in live.notifier.alerts)
    assert "WebSocket" in live.notifier.alerts[0][0] and "15m" in live.notifier.alerts[1][0]

    live.stream.connected, live.stream.disconnected_since = True, None
    live.market.staleness = lambda now=None: pd.Timedelta(minutes=2)
    await wd.check(NOW + timedelta(minutes=2))
    assert len(live.notifier.alerts) == 4 and not live.notifier.alerts[-1][1]  # báo hồi phục
    assert (tmp_path / "hb").exists()


async def test_watchdog_short_disconnect_is_quiet(tmp_path: Path) -> None:
    live = _live(tmp_path, connected=False, down_for_s=30, stale_min=5)
    await Watchdog(live).check(NOW)
    assert live.notifier.alerts == []


async def test_guard_reports_job_errors() -> None:
    errors: list[str] = []

    async def boom() -> None:
        raise RuntimeError("DB mất kết nối")

    async def on_error(text: str) -> None:
        errors.append(text)

    await _guard("phái sinh", boom, on_error)()  # không ném lỗi ra ngoài
    assert errors == ["Job phái sinh lỗi: RuntimeError: DB mất kết nối"]


def test_heartbeat_default_path() -> None:
    assert heartbeat_path("").name == "botfuturestrend.heartbeat"
    assert heartbeat_path("/x/y") == Path("/x/y")
