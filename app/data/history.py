"""Điều phối tải lịch sử nến cho backtest.

Quy trình đầy đủ (`run_full_history`):
1. Nến 1D của MỌI cặp USDT perpetual (kể cả đã delist) từ data.binance.vision.
2. Tính universe point-in-time từng tháng → bảng `universe_snapshots`.
3. Nến 15m/1h/4h cho hợp các cặp từng vào top N (+ BTCUSDT).
4. Bù phần đuôi (chưa có file tháng) bằng REST, chỉ nến đã đóng.
5. Báo cáo nến thiếu.

Chạy lại an toàn: tháng đã đủ nến trong DB được bỏ qua; ghi nến dùng ON CONFLICT DO NOTHING.
"""

import asyncio
import calendar
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

import httpx
from loguru import logger

from app.config import get_settings
from app.data import binance_vision as bv
from app.data.exchange import create_exchange, fetch_closed_klines
from app.data.gaps import find_gaps, missing_count
from app.data.timeframes import add_months, month_starts, tf_delta, to_utc, utcnow
from app.data.universe import point_in_time_universe, snapshot_window_start
from app.storage import repositories as repo
from app.storage.db import session_scope
from app.storage.enums import Timeframe

INTRADAY_TFS = (Timeframe.M15, Timeframe.H1, Timeframe.H4)
ALL_TFS = (*INTRADAY_TFS, Timeframe.D1)
BTC = "BTCUSDT"
COMPLETE_RATIO = 0.98  # tháng có ≥ 98% số nến lý thuyết coi như đã đủ


@dataclass
class Progress:
    total: int = 0
    done: int = 0
    inserted: int = 0
    missing: int = 0
    errors: list[str] = field(default_factory=list)

    def tick(self, inserted: int) -> None:
        self.done += 1
        self.inserted += inserted
        if self.done % 100 == 0 or self.done == self.total:
            logger.info(
                "Tiến độ {}/{} file | +{} nến | {} lỗi",
                self.done,
                self.total,
                self.inserted,
                len(self.errors),
            )


def expected_candles(month: date, tf: Timeframe) -> int:
    days = calendar.monthrange(month.year, month.month)[1]
    return int(days * 86400 / tf_delta(tf).total_seconds())


def _http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(60.0), follow_redirects=True)


async def download_symbol_tf(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    symbol: str,
    tf: Timeframe,
    start: date,
    end: date,
    progress: Progress,
    refresh_flow: bool = False,
) -> None:
    """Tải các tháng còn thiếu của một symbol/khung trong [start, end].

    `refresh_flow=True`: tháng "thiếu" = thiếu dữ liệu dòng tiền (tải lại để điền cột mới).
    """
    try:
        async with sem:
            months = [m for m in await bv.list_months(client, symbol, tf) if start <= m <= end]
        async with session_scope() as s:
            have = await repo.candle_month_counts(s, symbol, tf, require_flow=refresh_flow)
    except Exception as e:  # noqa: BLE001 — lỗi mạng/DB của một cặp không dừng cả lượt
        progress.errors.append(f"{symbol} {tf} (danh sách tháng): {type(e).__name__}: {e}")
        logger.warning("Lỗi lấy danh sách tháng {} {}: {}: {}", symbol, tf, type(e).__name__, e)
        return
    todo = [m for m in months if have.get(m, 0) < expected_candles(m, tf) * COMPLETE_RATIO]
    progress.total += len(todo)
    for month in todo:
        try:
            async with sem:
                data = await bv.download_month(client, symbol, tf, month)
            if data is None:
                progress.tick(0)
                continue
            df = bv.parse_kline_zip(data)
            async with session_scope() as s:
                n = await repo.bulk_insert_candles(s, df, symbol, tf)
            progress.tick(n)
        except Exception as e:  # noqa: BLE001 — ghi lỗi, tiếp tục file khác
            reason = f"{type(e).__name__}: {e}"  # vd ReadTimeout có message rỗng
            progress.errors.append(f"{symbol} {tf} {month:%Y-%m}: {reason}")
            logger.warning("Lỗi tải {} {} {:%Y-%m}: {}", symbol, tf, month, reason)
            progress.tick(0)


async def download_many(
    symbols: Iterable[str],
    tfs: Iterable[Timeframe],
    start: date,
    end: date,
    refresh_flow: bool = False,
) -> Progress:
    settings = get_settings()
    sem = asyncio.Semaphore(settings.data.download_concurrency)
    progress = Progress()
    async with _http_client() as client:
        tasks = [
            download_symbol_tf(client, sem, sym, tf, start, end, progress, refresh_flow)
            for sym in symbols
            for tf in tfs
        ]
        # Chia lô để không mở quá nhiều kết nối DB cùng lúc.
        batch = settings.data.download_concurrency * 4
        for i in range(0, len(tasks), batch):
            # return_exceptions: một task lỗi không làm thoát khối `async with client`
            # (đóng client) trong khi các task khác của lô vẫn đang tải.
            for res in await asyncio.gather(*tasks[i : i + batch], return_exceptions=True):
                if isinstance(res, BaseException):
                    progress.errors.append(f"{type(res).__name__}: {res}")
                    logger.warning("Task tải lỗi: {}: {}", type(res).__name__, res)
    return progress


async def build_universe_snapshots(first_month: date, last_month: date) -> list[str]:
    """Tính và lưu universe point-in-time; trả về hợp các symbol từng vào top N."""
    settings = get_settings()
    months = month_starts(first_month, last_month)
    async with session_scope() as s:
        daily = await repo.load_daily_quote_volume(
            s,
            snapshot_window_start(first_month, settings.data.universe_window_days),
            to_utc(add_months(last_month, 1)),
        )
    snap = point_in_time_universe(
        daily,
        months,
        settings.universe.top_n_by_volume,
        settings.universe.min_volume_24h_usd,
        settings.data.universe_window_days,
    )
    async with session_scope() as s:
        await repo.replace_universe_snapshots(s, snap)
    symbols = sorted(set(snap["symbol"]))
    logger.info(
        "Universe point-in-time: {} tháng, {} cặp khác nhau từng vào top {}",
        len(months),
        len(symbols),
        settings.universe.top_n_by_volume,
    )
    return symbols


async def sync_tail(symbols: Iterable[str], tfs: Iterable[Timeframe]) -> int:
    """Bù nến từ nến cuối trong DB tới hiện tại bằng REST (chỉ cặp còn niêm yết)."""
    ex = create_exchange()
    inserted = 0
    try:
        markets = await ex.load_markets()
        listed = {m["id"] for m in markets.values() if m.get("swap") and m.get("active")}
        for sym in symbols:
            if sym not in listed:
                continue
            for tf in tfs:
                async with session_scope() as s:
                    last = await repo.last_open_time(s, sym, tf)
                if last is None:
                    continue
                df = await fetch_closed_klines(ex, sym, tf, last + tf_delta(tf))
                async with session_scope() as s:
                    inserted += await repo.bulk_insert_candles(s, df, sym, tf)
    finally:
        await ex.close()
    logger.info("Bù đuôi bằng REST: +{} nến", inserted)
    return inserted


async def gap_report(
    symbols: Iterable[str], tfs: Iterable[Timeframe], fix: bool = False
) -> dict[tuple[str, str], list[tuple[datetime, datetime]]]:
    """Liệt kê nến thiếu; `fix=True` thử bù bằng REST (cặp đã delist không bù được)."""
    report: dict[tuple[str, str], list[tuple[datetime, datetime]]] = {}
    ex = create_exchange() if fix else None
    try:
        for sym in symbols:
            for tf in tfs:
                async with session_scope() as s:
                    df = await repo.load_candles(s, sym, tf)
                gaps = find_gaps(df["open_time"], tf)
                if not gaps:
                    continue
                if ex is not None:
                    for start, end in gaps:
                        try:
                            fill = await fetch_closed_klines(ex, sym, tf, start, end)
                        except Exception as e:  # noqa: BLE001
                            logger.warning("Không bù được {} {}: {}", sym, tf, e)
                            continue
                        async with session_scope() as s:
                            await repo.bulk_insert_candles(s, fill, sym, tf)
                    async with session_scope() as s:
                        df = await repo.load_candles(s, sym, tf)
                    gaps = find_gaps(df["open_time"], tf)
                if gaps:
                    report[(sym, str(tf))] = gaps
                    logger.info(
                        "{} {}: thiếu {} nến ở {} đoạn", sym, tf, missing_count(gaps, tf), len(gaps)
                    )
    finally:
        if ex is not None:
            await ex.close()
    return report


async def run_full_history(start: date | None = None) -> None:
    """Toàn bộ quy trình tải lịch sử cho backtest."""
    settings = get_settings()
    start = start or settings.data.history_start
    today = utcnow().date()
    first_month = date(start.year, start.month, 1)
    last_month = date(today.year, today.month, 1)

    async with _http_client() as client:
        all_symbols = await bv.list_symbols(client)
    logger.info("data.binance.vision: {} cặp USDT perpetual (gồm cả đã delist)", len(all_symbols))

    daily_start = add_months(first_month, -settings.data.warmup_months_daily)
    logger.info("Bước 1/4: nến 1D từ {}", daily_start)
    p1 = await download_many(all_symbols, [Timeframe.D1], daily_start, last_month)

    logger.info("Bước 2/4: universe point-in-time {} → {}", first_month, last_month)
    universe = await build_universe_snapshots(first_month, last_month)
    targets = sorted(set(universe) | {BTC})

    intraday_start = add_months(first_month, -settings.data.warmup_months_intraday)
    logger.info("Bước 3/4: nến 15m/1h/4h cho {} cặp từ {}", len(targets), intraday_start)
    p2 = await download_many(targets, INTRADAY_TFS, intraday_start, last_month)

    logger.info("Bước 4/4: bù đuôi bằng REST + kiểm tra nến thiếu")
    await sync_tail(targets, ALL_TFS)
    gaps = await gap_report(targets, ALL_TFS)

    errors = p1.errors + p2.errors
    logger.info(
        "Xong: +{} nến 1D, +{} nến intraday, {} cặp/khung còn thiếu nến, {} lỗi tải",
        p1.inserted,
        p2.inserted,
        len(gaps),
        len(errors),
    )
    for err in errors[:20]:
        logger.warning("Lỗi: {}", err)
