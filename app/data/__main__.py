"""CLI dữ liệu: `python -m app.data <lệnh>`.

universe                      cập nhật bảng symbols (top N live)
history [--from 2024-12-01]   tải lịch sử đầy đủ cho backtest (chạy lại được)
history --symbols BTCUSDT,ETHUSDT --tf 1h,4h   chỉ tải các cặp/khung chỉ định
sync [--symbols ...]          bù nến mới nhất bằng REST
gaps [--fix] [--symbols ...]  báo cáo (và thử bù) nến thiếu
derivatives                   chụp OI/funding/mark price một lần
"""

import argparse
import asyncio
from datetime import date

from loguru import logger

from app.config import get_settings
from app.data import history
from app.data.derivatives import snapshot_derivatives
from app.data.exchange import create_exchange
from app.data.funding import download_funding
from app.data.timeframes import add_months, utcnow
from app.data.universe import refresh_live_universe
from app.log import setup_logging
from app.storage import repositories as repo
from app.storage.db import get_engine, session_scope
from app.storage.enums import Timeframe


def _csv(value: str | None) -> list[str] | None:
    return [v.strip().upper() for v in value.split(",") if v.strip()] if value else None


def _tfs(value: str | None) -> list[Timeframe]:
    return [Timeframe(v.strip()) for v in value.split(",")] if value else list(history.ALL_TFS)


async def _symbols_or_default(symbols: list[str] | None) -> list[str]:
    """Mặc định: mọi cặp đã có nến intraday trong DB."""
    if symbols:
        return symbols
    async with session_scope() as s:
        return await repo.candle_symbols(s, Timeframe.H1)


async def cmd_universe(_: argparse.Namespace) -> None:
    ex = create_exchange()
    try:
        await refresh_live_universe(ex)
    finally:
        await ex.close()


async def cmd_history(args: argparse.Namespace) -> None:
    start = date.fromisoformat(args.start) if args.start else None
    symbols = _csv(args.symbols)
    if args.refresh_flow and symbols is None:  # mọi cặp từng vào universe + BTC
        async with session_scope() as s:
            snap = await repo.load_universe_snapshots(s)
        symbols = sorted(set(snap["symbol"]) | {history.BTC})
    if symbols is None:
        await history.run_full_history(start)
        return
    start = start or get_settings().data.history_start
    tfs = _tfs(args.tf)
    if args.refresh_flow:
        start = add_months(
            date(start.year, start.month, 1), -get_settings().data.warmup_months_intraday
        )
    progress = await history.download_many(symbols, tfs, start, utcnow().date(), args.refresh_flow)
    await history.sync_tail(symbols, tfs)
    logger.info("Xong: +{} nến, {} lỗi", progress.inserted, len(progress.errors))


async def cmd_funding(args: argparse.Namespace) -> None:
    symbols = _csv(args.symbols)
    if symbols is None:
        async with session_scope() as s:
            snap = await repo.load_universe_snapshots(s)
        symbols = sorted(set(snap["symbol"]) | {history.BTC})
    start = add_months(
        get_settings().data.history_start, -get_settings().data.warmup_months_intraday
    )
    await download_funding(symbols, start)


async def cmd_sync(args: argparse.Namespace) -> None:
    await history.sync_tail(await _symbols_or_default(_csv(args.symbols)), _tfs(args.tf))


async def cmd_gaps(args: argparse.Namespace) -> None:
    symbols = await _symbols_or_default(_csv(args.symbols))
    report = await history.gap_report(symbols, _tfs(args.tf), fix=args.fix)
    logger.info("{} cặp/khung còn thiếu nến", len(report))


async def cmd_derivatives(_: argparse.Namespace) -> None:
    async with session_scope() as s:
        symbols = await repo.universe_symbols(s)
    if not symbols:
        logger.warning("Bảng symbols trống — chạy `python -m app.data universe` trước")
        return
    ex = create_exchange()
    try:
        await snapshot_derivatives(ex, symbols)
    finally:
        await ex.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m app.data",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("universe").set_defaults(func=cmd_universe)

    p = sub.add_parser("history")
    p.add_argument("--from", dest="start", help="YYYY-MM-DD (mặc định data.history_start)")
    p.add_argument("--symbols", help="danh sách cách nhau bởi dấu phẩy")
    p.add_argument("--tf", help="vd 15m,1h,4h,1d (mặc định: cả 4)")
    p.add_argument(
        "--refresh-flow",
        action="store_true",
        help="tải lại tháng còn thiếu dữ liệu dòng tiền (taker buy, số lệnh)",
    )
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("funding")
    p.add_argument("--symbols", help="mặc định: mọi cặp từng vào universe + BTC")
    p.set_defaults(func=cmd_funding)

    p = sub.add_parser("sync")
    p.add_argument("--symbols")
    p.add_argument("--tf")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("gaps")
    p.add_argument("--symbols")
    p.add_argument("--tf")
    p.add_argument("--fix", action="store_true", help="thử bù nến thiếu bằng REST")
    p.set_defaults(func=cmd_gaps)

    sub.add_parser("derivatives").set_defaults(func=cmd_derivatives)

    args = parser.parse_args()
    setup_logging(get_settings().log_level)

    async def run() -> None:
        try:
            await args.func(args)
        finally:
            await get_engine().dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
