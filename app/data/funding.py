"""Lịch sử funding rate (REST /fapi/v1/fundingRate) → bảng funding_rates."""

import asyncio
from datetime import date

import pandas as pd
from loguru import logger

from app.data.exchange import create_exchange
from app.data.timeframes import to_utc
from app.storage import repositories as repo
from app.storage.db import session_scope

PAGE = 1000


def parse_funding(rows: list[dict]) -> list[dict]:
    """Bản ghi API → dòng DB (funding_time UTC, funding_rate, mark_price)."""
    out = []
    for r in rows:
        mark = r.get("markPrice")
        t = pd.Timestamp(int(r["fundingTime"]), unit="ms", tz="UTC")
        out.append({
            "funding_time": t.to_pydatetime(),
            "funding_rate": float(r["fundingRate"]),
            "mark_price": float(mark) if mark not in (None, "") else None,
        })  # fmt: skip
    return out


async def download_funding(symbols: list[str], start: date, concurrency: int = 4) -> int:
    """Tải funding từ kỳ cuối đã có (hoặc `start`) tới hiện tại. Cặp đã delist trả rỗng."""
    ex = create_exchange()
    sem = asyncio.Semaphore(concurrency)
    total = 0
    done = 0

    async def one(sym: str) -> None:
        nonlocal total, done
        async with sem:
            async with session_scope() as s:
                last = await repo.last_funding_time(s, sym)
            cursor = (
                int((pd.Timestamp(last) if last else pd.Timestamp(to_utc(start))).value // 10**6)
                + 1
            )
            rows: list[dict] = []
            try:
                while True:
                    page = await ex.fapiPublicGetFundingRate(
                        {"symbol": sym, "startTime": cursor, "limit": PAGE}
                    )
                    if not page:
                        break
                    rows += parse_funding(page)
                    if len(page) < PAGE:
                        break
                    cursor = int(page[-1]["fundingTime"]) + 1
            except Exception as e:  # noqa: BLE001 — cặp lỗi/đã delist: bỏ qua
                logger.warning("{}: không lấy được funding ({}: {})", sym, type(e).__name__, e)
            async with session_scope() as s:
                total += await repo.upsert_funding(s, sym, rows)
            done += 1
            if done % 50 == 0 or done == len(symbols):
                logger.info("Funding: {}/{} cặp, +{} kỳ", done, len(symbols), total)

    try:
        await asyncio.gather(*(one(s) for s in symbols))
    finally:
        await ex.close()
    return total
