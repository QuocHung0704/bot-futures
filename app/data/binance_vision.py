"""Tải nến lịch sử từ data.binance.vision (Binance USD-M futures).

- File tháng: data/futures/um/monthly/klines/{SYM}/{tf}/{SYM}-{tf}-{YYYY-MM}.zip (+ .CHECKSUM)
- Danh sách symbol (gồm cả cặp đã delist) lấy qua S3 listing, phân trang bằng NextMarker.
"""

import asyncio
import hashlib
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date

import httpx
import pandas as pd
from loguru import logger

BASE_URL = "https://data.binance.vision"
LIST_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
KLINES_PREFIX = "data/futures/um/monthly/klines/"
_S3_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
_MONTH_RE = re.compile(r"-(\d{4})-(\d{2})\.zip$")

CANDLE_COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume", "quote_volume", "trade_count",
    "taker_buy_volume",
]  # fmt: skip


# --- S3 listing --------------------------------------------------------------
def parse_listing(xml_text: str) -> tuple[list[str], list[str], str | None]:
    """Đọc XML S3 → (prefixes thư mục con, keys file, next_marker nếu còn trang)."""
    root = ET.fromstring(xml_text)
    prefixes = [p.text or "" for p in root.findall("s3:CommonPrefixes/s3:Prefix", _S3_NS)]
    keys = [k.text or "" for k in root.findall("s3:Contents/s3:Key", _S3_NS)]
    truncated = (root.findtext("s3:IsTruncated", default="false", namespaces=_S3_NS)) == "true"
    next_marker = root.findtext("s3:NextMarker", namespaces=_S3_NS) if truncated else None
    if truncated and not next_marker:
        next_marker = (keys or prefixes)[-1]
    return prefixes, keys, next_marker


RETRY_ATTEMPTS = 4
RETRY_STATUS = {429, 500, 502, 503, 504}


async def get_with_retry(
    client: httpx.AsyncClient, url: str, params: dict[str, str] | None = None
) -> httpx.Response:
    """GET có thử lại (lỗi mạng/timeout, 429, 5xx), chờ tăng dần 1s, 2s, 4s.

    Trả về response cuối cùng (kể cả 404) để nơi gọi tự xử lý mã trạng thái.
    """
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            resp = await client.get(url, params=params)
        except (httpx.TransportError, OSError) as e:  # OSError: lỗi socket Windows chưa bọc
            if attempt == RETRY_ATTEMPTS:
                raise
            logger.debug("Thử lại {} ({}/{}): {}", url, attempt, RETRY_ATTEMPTS, type(e).__name__)
        else:
            if resp.status_code not in RETRY_STATUS or attempt == RETRY_ATTEMPTS:
                return resp
            logger.debug(
                "Thử lại {} ({}/{}): HTTP {}", url, attempt, RETRY_ATTEMPTS, resp.status_code
            )
        await asyncio.sleep(2 ** (attempt - 1))
    raise AssertionError("unreachable")


async def _list_all(client: httpx.AsyncClient, prefix: str) -> tuple[list[str], list[str]]:
    prefixes: list[str] = []
    keys: list[str] = []
    marker: str | None = ""
    while marker is not None:
        params = {"prefix": prefix, "delimiter": "/"}
        if marker:
            params["marker"] = marker
        resp = await get_with_retry(client, LIST_URL, params=params)
        resp.raise_for_status()
        p, k, marker = parse_listing(resp.text)
        prefixes += p
        keys += k
    return prefixes, keys


def is_usdt_perpetual(symbol: str) -> bool:
    """Cặp USDT perpetual: kết thúc bằng USDT, không có '_' (cặp quý có dạng BTCUSDT_250328)."""
    return symbol.endswith("USDT") and "_" not in symbol


async def list_symbols(client: httpx.AsyncClient) -> list[str]:
    """Mọi symbol USDT perpetual từng có dữ liệu (kể cả đã delist)."""
    prefixes, _ = await _list_all(client, KLINES_PREFIX)
    symbols = [p[len(KLINES_PREFIX) :].rstrip("/") for p in prefixes]
    return sorted(s for s in symbols if is_usdt_perpetual(s))


async def list_months(client: httpx.AsyncClient, symbol: str, tf: str) -> list[date]:
    """Các tháng có file zip cho symbol/tf."""
    _, keys = await _list_all(client, f"{KLINES_PREFIX}{symbol}/{tf}/")
    months = []
    for key in keys:
        m = _MONTH_RE.search(key)
        if m and key.endswith(".zip"):
            months.append(date(int(m.group(1)), int(m.group(2)), 1))
    return sorted(months)


# --- Tải và đọc file ----------------------------------------------------------
def month_url(symbol: str, tf: str, month: date) -> str:
    name = f"{symbol}-{tf}-{month:%Y-%m}.zip"
    return f"{BASE_URL}/{KLINES_PREFIX}{symbol}/{tf}/{name}"


async def download_month(
    client: httpx.AsyncClient, symbol: str, tf: str, month: date
) -> bytes | None:
    """Tải zip của một tháng và kiểm tra sha256. Trả None nếu không có file (404)."""
    url = month_url(symbol, tf, month)
    resp = await get_with_retry(client, url)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.content
    chk = await get_with_retry(client, url + ".CHECKSUM")
    if chk.status_code == 200:
        expected = chk.text.split()[0].strip().lower()
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise ValueError(f"Sai checksum {url}: {actual} != {expected}")
    else:
        logger.warning("Không có CHECKSUM cho {}", url)
    return data


def parse_kline_zip(data: bytes) -> pd.DataFrame:
    """Đọc zip CSV kline → DataFrame [open_time(UTC), OHLCV, quote_volume, trade_count,
    taker_buy_volume].

    Tự nhận file có/không có dòng header; open_time có thể là mili giây hoặc micro giây.
    """
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".csv"))
        raw = zf.read(name)
    has_header = raw[:9] == b"open_time"
    df = pd.read_csv(
        io.BytesIO(raw),
        header=None,
        skiprows=1 if has_header else 0,
        usecols=[0, 1, 2, 3, 4, 5, 7, 8, 9],
        names=CANDLE_COLUMNS,
        dtype={c: "float64" for c in CANDLE_COLUMNS[1:]} | {"open_time": "int64"},
    )
    return normalize_open_time(df)


def normalize_open_time(df: pd.DataFrame) -> pd.DataFrame:
    """open_time số nguyên (ms hoặc µs) → Timestamp UTC."""
    if df.empty:
        df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
        return df
    unit = "us" if df["open_time"].iloc[0] > 10**14 else "ms"
    df["open_time"] = pd.to_datetime(df["open_time"], unit=unit, utc=True)
    return df
