import io
import zipfile
from datetime import date

import httpx
import pandas as pd
import pytest

from app.data import binance_vision as bv
from app.data.binance_vision import (
    is_usdt_perpetual,
    month_url,
    parse_kline_zip,
    parse_listing,
)
from app.data.exchange import klines_to_df

HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,"
    "taker_buy_volume,taker_buy_quote_volume,ignore\n"
)
ROW_MS = "1733011200000,96475.20,96746.30,96313.00,96403.20,4201.075,1733014799999,405464385.148,79914,2372.155,228943805.01,0\n"  # noqa: E501
ROW2_MS = "1733014800000,96403.20,96500.00,96300.00,96450.00,100.5,1733018399999,9693225.0,100,50,4800000,0\n"  # noqa: E501


def _zip(csv_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("BTCUSDT-1h-2024-12.csv", csv_text)
    return buf.getvalue()


def test_parse_zip_with_header() -> None:
    df = parse_kline_zip(_zip(HEADER + ROW_MS + ROW2_MS))
    assert list(df.columns) == [
        "open_time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "quote_volume",
        "trade_count",
        "taker_buy_volume",
    ]
    assert len(df) == 2
    assert df["open_time"].iloc[0] == pd.Timestamp("2024-12-01T00:00:00Z")
    assert df["close"].iloc[0] == 96403.2
    assert df["quote_volume"].iloc[0] == 405464385.148
    assert df["trade_count"].iloc[0] == 79914 and df["taker_buy_volume"].iloc[0] == 2372.155


def test_parse_zip_without_header() -> None:
    df = parse_kline_zip(_zip(ROW_MS + ROW2_MS))
    assert len(df) == 2
    assert df["open_time"].iloc[1] == pd.Timestamp("2024-12-01T01:00:00Z")


def test_parse_zip_microseconds() -> None:
    row_us = ROW_MS.replace("1733011200000,", "1733011200000000,", 1)
    df = parse_kline_zip(_zip(HEADER + row_us))
    assert df["open_time"].iloc[0] == pd.Timestamp("2024-12-01T00:00:00Z")


def test_klines_to_df_same_format_as_zip() -> None:
    raw = [[1733011200000, "96475.20", "96746.30", "96313.00", "96403.20", "4201.075",
            1733014799999, "405464385.148", 79914, "2372.155", "228943805.01", "0"]]  # fmt: skip
    df = klines_to_df(raw)
    expected = parse_kline_zip(_zip(HEADER + ROW_MS))
    pd.testing.assert_frame_equal(df, expected)


LISTING = """<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <IsTruncated>true</IsTruncated>
  <NextMarker>data/futures/um/monthly/klines/ETHUSDT/</NextMarker>
  <CommonPrefixes><Prefix>data/futures/um/monthly/klines/BTCUSDT/</Prefix></CommonPrefixes>
  <CommonPrefixes><Prefix>data/futures/um/monthly/klines/ETHUSDT/</Prefix></CommonPrefixes>
  <Contents><Key>data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-12.zip</Key></Contents>
</ListBucketResult>"""


def test_parse_listing() -> None:
    prefixes, keys, marker = parse_listing(LISTING)
    assert prefixes[-1].endswith("ETHUSDT/")
    assert keys == ["data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-12.zip"]
    assert marker == "data/futures/um/monthly/klines/ETHUSDT/"


def test_parse_listing_last_page() -> None:
    xml = LISTING.replace("<IsTruncated>true", "<IsTruncated>false")
    assert parse_listing(xml)[2] is None


def test_symbol_filter_and_url() -> None:
    assert is_usdt_perpetual("BTCUSDT")
    assert not is_usdt_perpetual("BTCUSDT_250328")  # hợp đồng quý
    assert not is_usdt_perpetual("ETHUSDC")
    assert month_url("BTCUSDT", "1h", date(2024, 12, 1)).endswith(
        "/data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-12.zip"
    )


async def test_get_with_retry_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bv.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("timeout", request=request)
        if calls["n"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, content=b"ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resp = await bv.get_with_retry(client, "https://example.test/f.zip")
    assert resp.status_code == 200 and calls["n"] == 3


async def test_get_with_retry_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bv.asyncio, "sleep", _no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.ConnectError):
            await bv.get_with_retry(client, "https://example.test/f.zip")


async def test_get_with_retry_returns_404_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bv.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resp = await bv.get_with_retry(client, "https://example.test/missing.zip")
    assert resp.status_code == 404 and calls["n"] == 1


async def _no_sleep(_: float) -> None:
    return None


def test_parse_funding() -> None:
    from app.data.funding import parse_funding

    rows = parse_funding([{"symbol": "BTCUSDT", "fundingTime": 1733011200000,
                           "fundingRate": "0.00015901", "markPrice": "96462.19"},
                          {"symbol": "X", "fundingTime": 1733040000000, "fundingRate": "-0.0001",
                           "markPrice": ""}])  # fmt: skip
    assert rows[0]["funding_time"].isoformat() == "2024-12-01T00:00:00+00:00"
    assert rows[0]["funding_rate"] == 0.00015901 and rows[0]["mark_price"] == 96462.19
    assert rows[1]["mark_price"] is None


async def test_get_with_retry_retries_raw_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bv.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(121, "The semaphore timeout period has expired")
        return httpx.Response(200, content=b"ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resp = await bv.get_with_retry(client, "https://example.test/f.zip")
    assert resp.status_code == 200 and calls["n"] == 2
