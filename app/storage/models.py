"""ORM models (SQLAlchemy 2). Schema gốc: SPEC §12, kèm bảng phụ trợ.

Quy ước: thời gian lưu UTC (timestamptz); giá dùng NUMERIC (Decimal) để không sai số;
enum lưu text + CHECK. `candles` và `derivatives_snapshots` là hypertable TimescaleDB
(tạo trong migration, không thể hiện ở ORM).

Cách đọc file này (cú pháp SQLAlchemy 2):
- Mỗi class kế thừa `Base` = một bảng trong PostgreSQL; `__tablename__` là tên bảng.
- Mỗi thuộc tính `ten: Mapped[KieuPython] = mapped_column(KieuSQL, ...)` = một cột.
  + `Mapped[str]`        → cột bắt buộc có giá trị (NOT NULL).
  + `Mapped[str | None]` → cột được phép để trống (NULL).
  + `primary_key=True`   → cột thuộc khoá chính (định danh duy nhất mỗi dòng).
    Nhiều cột cùng primary_key=True → khoá chính ghép (tổ hợp phải duy nhất).
  + `nullable=False`     → ép NOT NULL (ghi rõ cho dễ đọc).
  + `server_default=...` → giá trị mặc định do PostgreSQL tự điền khi INSERT không truyền.
  + `onupdate=...`       → SQLAlchemy tự đặt lại giá trị mỗi khi UPDATE dòng đó.
- `__table_args__` chứa ràng buộc (CHECK, UNIQUE) và index của bảng.
- Đổi model ở đây KHÔNG tự đổi DB: phải viết migration mới trong `migrations/versions/`.
"""

# --- Kiểu dữ liệu Python tương ứng với cột ---
from datetime import date, datetime  # cột thời gian → datetime (luôn có timezone UTC)
from decimal import Decimal  # cột NUMERIC → Decimal (tính giá chính xác, không lỗi float)
from typing import Any  # dùng cho cột JSON (nội dung tuỳ ý)

# --- Kiểu cột SQL và công cụ tạo ràng buộc/index ---
from sqlalchemy import (
    ARRAY,  # mảng PostgreSQL, ví dụ text[]
    BigInteger,  # số nguyên 64-bit (id tăng dần, message_id Telegram)
    Boolean,  # true/false
    CheckConstraint,  # ràng buộc CHECK: DB từ chối dữ liệu sai điều kiện
    Date,  # ngày (không có giờ)
    DateTime,  # thời gian
    ForeignKey,  # khoá ngoại: liên kết sang bảng khác
    Index,  # index: tăng tốc truy vấn theo cột
    Integer,  # số nguyên 32-bit
    Numeric,  # số thập phân chính xác tuyệt đối (giá, R, %)
    SmallInteger,  # số nguyên nhỏ 16-bit (điểm 0–100)
    Text,  # chuỗi không giới hạn độ dài
    UniqueConstraint,  # ràng buộc UNIQUE: không cho trùng
    func,  # gọi hàm SQL, ví dụ func.now() → now()
    text,  # viết đoạn SQL thô, ví dụ text("false")
)
from sqlalchemy.dialects.postgresql import JSONB  # JSON nhị phân của PostgreSQL (truy vấn được)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.storage.base import Base, enum_check  # enum_check: tạo CHECK "cột IN (giá trị enum)"
from app.storage.enums import (
    OPEN_STATES,
    EventType,
    Grade,
    Mode,
    NewsKind,
    Setup,
    Severity,
    Side,
    SignalState,
    SymbolStatus,
    Timeframe,
)

# Kiểu "timestamptz": PostgreSQL lưu mốc thời gian tuyệt đối (quy về UTC),
# đọc ra là datetime có timezone. Hiển thị giờ VN chỉ làm ở tầng gửi tin.
TZ = DateTime(timezone=True)


def _now() -> Any:
    """Cột thời gian bắt buộc, mặc định = thời điểm INSERT (now() của PostgreSQL)."""
    return mapped_column(TZ, nullable=False, server_default=func.now())


# =============================================================================
# candles — lịch sử nến OHLCV
# =============================================================================
class Candle(Base):
    """Nến OHLCV đã đóng (hypertable theo open_time)."""

    __tablename__ = "candles"
    # CHECK: timeframe chỉ được là '15m', '1h', '4h', '1d' (lấy từ enum Timeframe).
    __table_args__ = (enum_check("timeframe", Timeframe),)

    # Khoá chính ghép (symbol, timeframe, open_time): mỗi coin, mỗi khung,
    # mỗi thời điểm mở nến chỉ có đúng 1 nến → ghi lại nến cũ không bị nhân đôi.
    symbol: Mapped[str] = mapped_column(Text, primary_key=True)  # vd "BTCUSDT"
    timeframe: Mapped[str] = mapped_column(Text, primary_key=True)  # vd "1h"
    # Thời điểm MỞ nến (UTC). TimescaleDB chia bảng thành từng khối 7 ngày theo cột này.
    open_time: Mapped[datetime] = mapped_column(TZ, primary_key=True)
    open: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # giá mở
    high: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # giá cao nhất
    low: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # giá thấp nhất
    close: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # giá đóng
    volume: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # khối lượng (đơn vị coin)
    # Khối lượng quy USDT (giá × khối lượng); dùng xếp hạng universe theo volume.
    quote_volume: Mapped[Decimal | None] = mapped_column(Numeric)
    # Khối lượng mua chủ động (taker buy, đơn vị coin) — dòng tiền: bán = volume − mua.
    taker_buy_volume: Mapped[Decimal | None] = mapped_column(Numeric)
    trade_count: Mapped[int | None] = mapped_column(BigInteger)  # số lệnh khớp trong nến


# =============================================================================
# symbols — danh sách cặp giao dịch (universe)
# =============================================================================
class Symbol(Base):
    """Universe: cặp USDT-M perpetual, cập nhật hằng ngày theo volume 24h."""

    __tablename__ = "symbols"
    __table_args__ = (
        # CHECK: status chỉ là 'active' hoặc 'delisted'.
        enum_check("status", SymbolStatus),
        # Index ghép: truy vấn "các coin đang trong universe, xếp theo hạng volume" chạy nhanh.
        Index("ix_symbols_universe", "in_universe", "volume_rank"),
    )

    symbol: Mapped[str] = mapped_column(Text, primary_key=True)  # vd "SOLUSDT"
    exchange: Mapped[str] = mapped_column(Text, nullable=False)  # vd "binanceusdm"
    base: Mapped[str] = mapped_column(Text, nullable=False)  # đồng cơ sở, vd "SOL"
    quote: Mapped[str] = mapped_column(Text, nullable=False)  # đồng định giá, vd "USDT"
    # Trạng thái niêm yết; mặc định 'active', chuyển 'delisted' khi sàn gỡ cặp.
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=SymbolStatus.ACTIVE.value
    )
    volume_24h_usd: Mapped[Decimal | None] = mapped_column(Numeric)  # volume 24h quy USD
    spread_pct: Mapped[Decimal | None] = mapped_column(Numeric)  # chênh lệch bid/ask (%)
    volume_rank: Mapped[int | None] = mapped_column(Integer)  # hạng theo volume (1 = lớn nhất)
    # True nếu coin nằm trong top N được quét (UNIVERSE__TOP_N_BY_VOLUME).
    in_universe: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # True nếu người dùng loại trừ coin này qua /settings (không bao giờ quét).
    excluded: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    listed_at: Mapped[datetime | None] = mapped_column(TZ)  # ngày sàn niêm yết cặp
    updated_at: Mapped[datetime] = _now()  # lần cập nhật gần nhất


# =============================================================================
# funding_rates — lịch sử funding (mỗi 8h) để làm đặc trưng backtest
# =============================================================================
class FundingRate(Base):
    """Funding rate thực tế từng kỳ (REST /fapi/v1/fundingRate), dạng tỉ lệ (0.0001 = 0.01%)."""

    __tablename__ = "funding_rates"

    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    funding_time: Mapped[datetime] = mapped_column(TZ, primary_key=True)
    funding_rate: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    mark_price: Mapped[Decimal | None] = mapped_column(Numeric)


# =============================================================================
# universe_snapshots — top N coin của từng tháng (cho backtest)
# =============================================================================
class UniverseSnapshot(Base):
    """Universe point-in-time: top N theo volume, tính từ dữ liệu TRƯỚC ngày đầu tháng.

    Backtest tháng M chỉ giao dịch các coin có trong snapshot tháng M → tránh
    survivorship bias (bỏ sót coin từng mạnh rồi sập / bị delist).
    """

    __tablename__ = "universe_snapshots"

    month: Mapped[date] = mapped_column(Date, primary_key=True)  # ngày đầu tháng, vd 2025-03-01
    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)  # 1 = volume lớn nhất
    # Volume trung bình/ngày (USDT) trong cửa sổ N ngày ngay trước tháng.
    avg_quote_volume_usd: Mapped[Decimal] = mapped_column(Numeric, nullable=False)


# =============================================================================
# derivatives_snapshots — dữ liệu phái sinh theo thời gian
# =============================================================================
class DerivativesSnapshot(Base):
    """Mark price, open interest, funding lấy định kỳ qua REST (hypertable theo ts)."""

    __tablename__ = "derivatives_snapshots"

    # Khoá chính ghép (symbol, ts): mỗi coin một bản ghi cho mỗi lần lấy dữ liệu.
    symbol: Mapped[str] = mapped_column(Text, primary_key=True)
    ts: Mapped[datetime] = mapped_column(TZ, primary_key=True)  # thời điểm lấy (UTC)
    # Mark price: giá sàn dùng tính lãi/lỗ và thanh lý (khác last price khi có râu nến).
    mark_price: Mapped[Decimal | None] = mapped_column(Numeric)
    open_interest: Mapped[Decimal | None] = mapped_column(Numeric)  # OI tính bằng coin
    open_interest_usd: Mapped[Decimal | None] = mapped_column(Numeric)  # OI quy USD
    # Funding rate mỗi kỳ 8h, dạng tỉ lệ (0.0001 = 0.01%). Dương → phe LONG trả phí.
    funding_rate: Mapped[Decimal | None] = mapped_column(Numeric)
    next_funding_at: Mapped[datetime | None] = mapped_column(TZ)  # thời điểm trả funding kế tiếp


# Chuỗi SQL "'ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT'" dùng cho partial index bên dưới.
_OPEN_STATES_SQL = ", ".join(f"'{s.value}'" for s in sorted(OPEN_STATES))


# =============================================================================
# signals — mỗi dòng là một tín hiệu LONG/SHORT gửi cho người dùng
# =============================================================================
class Signal(Base):
    """Tín hiệu giao dịch và kết quả cuối theo R."""

    __tablename__ = "signals"
    __table_args__ = (
        # CHECK theo enum: DB tự từ chối giá trị lạ (vd side='BUY' sẽ bị lỗi).
        enum_check("side", Side),  # LONG | SHORT
        enum_check("setup", Setup),  # trend_pullback | breakout_retest | ...
        enum_check("mode", Mode),  # balanced | high_winrate
        enum_check("grade", Grade),  # A | B
        enum_check("state", SignalState),  # PENDING | ACTIVE | ... (SPEC §7)
        CheckConstraint("score BETWEEN 0 AND 100", name="score_range"),
        # Vùng entry hợp lệ: cận dưới không được lớn hơn cận trên.
        CheckConstraint("entry_low <= entry_high", name="entry_zone"),
        # Kiểm tra cooldown: "coin X, hướng Y có tín hiệu nào trong 4 giờ qua không?"
        Index("ix_signals_symbol_side_created", "symbol", "side", "created_at"),
        # /stats lọc theo khoảng thời gian (7d, 30d).
        Index("ix_signals_created_at", "created_at"),
        # Partial index: chỉ đánh index các dòng đang mở (PENDING/ACTIVE/TP1_HIT/TP2_HIT).
        # Position Monitor quét các lệnh này liên tục; lệnh đã đóng không làm index phình to.
        Index(
            "ix_signals_open_state",
            "state",
            postgresql_where=text(f"state IN ({_OPEN_STATES_SQL})"),
        ),
    )

    # --- Định danh và phân loại ---
    # Số thứ tự tự tăng (1, 2, 3...), chính là "#128" trong tin nhắn Telegram.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(Text, nullable=False)  # vd "SOLUSDT"
    side: Mapped[str] = mapped_column(Text, nullable=False)  # LONG | SHORT
    setup: Mapped[str] = mapped_column(Text, nullable=False)  # setup nào sinh ra tín hiệu
    mode: Mapped[str] = mapped_column(Text, nullable=False)  # chế độ lúc tạo tín hiệu
    # True = lệnh đuổi (entry now, market): bỏ qua PENDING, rủi ro 0.5%, hiệu lực 5 phút.
    is_chase: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    score: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # điểm 0–100 (SPEC §5.2)
    grade: Mapped[str] = mapped_column(Text, nullable=False)  # A (≥ 80) | B (70–79)

    # --- Các mức giá của kế hoạch giao dịch (SPEC §6) ---
    entry_low: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # cận dưới vùng entry
    entry_high: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # cận trên vùng entry
    # Giá entry tham chiếu (giữa vùng); dùng tính 1R = |entry_price − sl|.
    entry_price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    sl: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # stop loss BAN ĐẦU (không đổi)
    # SL hiện hành: sau TP1 dời về hoà vốn, sau TP2 chạy theo trailing. NULL = vẫn là `sl`.
    current_sl: Mapped[Decimal | None] = mapped_column(Numeric)
    tp1: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # chốt lời 1
    tp2: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # chốt lời 2
    tp3: Mapped[Decimal | None] = mapped_column(Numeric)  # chốt lời 3 (high_winrate không có)
    # Mức vô hiệu in trong tin đầu tiên: nến 15m đóng qua mức này → HỦY / CẮT LỆNH (SPEC §8).
    invalidation_level: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    # Swing low/high 1H tạo setup, hoặc vùng vừa phá (lệnh đuổi) — dùng cho SPEC §8.
    structure_level: Mapped[Decimal | None] = mapped_column(Numeric)
    risk_pct: Mapped[Decimal] = mapped_column(Numeric, nullable=False)  # % vốn rủi ro: 1.0 / 0.5

    # --- Trạng thái ---
    # Vị trí trong state machine; tín hiệu mới mặc định PENDING.
    state: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=SignalState.PENDING.value
    )
    # Lý do + điểm thành phần dạng JSON, vd {"adx_4h": 28, "oi_4h_pct": 3.1, "trend": 20}.
    # Mặc định là object rỗng {}.
    reasons: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    # --- Mốc thời gian vòng đời (UTC) ---
    created_at: Mapped[datetime] = _now()  # lúc tạo tín hiệu
    # Lần sửa gần nhất: INSERT thì DB điền now(); mỗi UPDATE thì SQLAlchemy đặt lại now().
    updated_at: Mapped[datetime] = mapped_column(
        TZ, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    # Hạn khớp lệnh: created_at + 4 nến 1H (lệnh đuổi: + 5 phút). Quá hạn → EXPIRED.
    expires_at: Mapped[datetime | None] = mapped_column(TZ)
    filled_at: Mapped[datetime | None] = mapped_column(TZ)  # lúc giá chạm vùng entry (ACTIVE)
    tp1_hit_at: Mapped[datetime | None] = mapped_column(TZ)  # lúc chạm TP1
    tp2_hit_at: Mapped[datetime | None] = mapped_column(TZ)  # lúc chạm TP2
    # Lúc vào trạng thái cuối (CLOSED/STOPPED/CANCELLED/CUT/EXPIRED).
    closed_at: Mapped[datetime | None] = mapped_column(TZ)

    # --- Kết quả ---
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric)  # giá thoát phần cuối cùng
    # Tổng R sau phí của mọi phần đã chốt (vd +1.4, −1, 0). Lệnh CUT cũng phải ghi (thống kê
    # trung thực). NULL = lệnh chưa kết thúc.
    result_r: Mapped[Decimal | None] = mapped_column(Numeric)
    # ID tin nhắn Telegram gốc; mọi cập nhật sau đó reply vào tin này để thành chuỗi.
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)

    # Quan hệ 1-nhiều (không phải cột): `signal.events` trả về danh sách SignalEvent.
    # cascade="all, delete-orphan": xoá tín hiệu thì xoá luôn các event của nó.
    # passive_deletes=True: để PostgreSQL tự xoá qua ON DELETE CASCADE (nhanh hơn).
    events: Mapped[list["SignalEvent"]] = relationship(
        back_populates="signal", cascade="all, delete-orphan", passive_deletes=True
    )


# =============================================================================
# signal_events — nhật ký mọi chuyện xảy ra với một tín hiệu
# =============================================================================
class SignalEvent(Base):
    """Mọi chuyển trạng thái và cảnh báo của một tín hiệu."""

    __tablename__ = "signal_events"
    __table_args__ = (
        enum_check("type", EventType),  # loại sự kiện: state_change, shock_candle...
        enum_check("severity", Severity),  # urgent | high | medium | low | info
        # nullable=True: cột được NULL (sự kiện không phải chuyển trạng thái).
        enum_check("from_state", SignalState, nullable=True),
        enum_check("to_state", SignalState, nullable=True),
        # Lấy lịch sử của 1 tín hiệu theo thứ tự thời gian; cũng dùng cho anti-spam
        # ("loại cảnh báo này đã gửi trong 30 phút qua chưa?").
        Index("ix_signal_events_signal_created", "signal_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Khoá ngoại → signals.id: event phải thuộc một tín hiệu có thật.
    # ondelete="CASCADE": xoá tín hiệu thì PostgreSQL tự xoá các event của nó.
    signal_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("signals.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)  # xem enum EventType
    # Mức độ; mặc định 'info'. 'urgent' = [CẮT LỆNH NGAY]/[HỦY LỆNH], bỏ qua anti-spam.
    severity: Mapped[str] = mapped_column(Text, nullable=False, server_default=Severity.INFO.value)
    # Chỉ có giá trị khi type='state_change', vd from_state='ACTIVE', to_state='TP1_HIT'.
    from_state: Mapped[str | None] = mapped_column(Text)
    to_state: Mapped[str | None] = mapped_column(Text)
    price: Mapped[Decimal | None] = mapped_column(Numeric)  # giá thị trường lúc xảy ra sự kiện
    # Lãi/lỗ theo R tại thời điểm sự kiện (vd cảnh báo cắt lệnh: −0.54R).
    r_at_event: Mapped[Decimal | None] = mapped_column(Numeric)
    # Chi tiết thêm tuỳ loại, vd {"atr_mult": 3.4} cho nến sốc, {"action": "cut"} khi bấm nút.
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = _now()
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)  # tin cảnh báo đã gửi

    # Chiều ngược của Signal.events: `event.signal` trả về tín hiệu cha.
    signal: Mapped[Signal] = relationship(back_populates="events")


# =============================================================================
# news_events — tin vĩ mô có lịch và tin nóng
# =============================================================================
class NewsEvent(Base):
    """Tin vĩ mô có lịch và tin nóng ngoài lịch."""

    __tablename__ = "news_events"
    __table_args__ = (
        enum_check("kind", NewsKind),  # scheduled (CPI, FOMC...) | breaking (hack, delist...)
        # Cùng nguồn + cùng mã tin chỉ lưu 1 lần → đọc lại RSS không bị trùng tin.
        # Lưu ý: PostgreSQL coi các NULL là khác nhau, nên tin không có external_id không bị chặn.
        UniqueConstraint("source", "external_id", name="uq_news_events_source_external_id"),
        Index("ix_news_events_scheduled_at", "scheduled_at"),  # tìm tin sắp diễn ra
        Index("ix_news_events_created_at", "created_at"),  # tin nóng mới nhất
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)  # vd "binance_announcements"
    external_id: Mapped[str | None] = mapped_column(Text)  # mã tin phía nguồn — chống trùng tin
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # scheduled | breaking
    title: Mapped[str] = mapped_column(Text, nullable=False)  # tiêu đề, vd "CPI Mỹ"
    url: Mapped[str | None] = mapped_column(Text)  # link bài gốc
    summary: Mapped[str | None] = mapped_column(Text)  # tóm tắt (có thể do LLM viết)
    scheduled_at: Mapped[datetime | None] = mapped_column(TZ)  # giờ công bố (tin có lịch)
    published_at: Mapped[datetime | None] = mapped_column(TZ)  # giờ đăng (tin nóng)
    # Số liệu tin vĩ mô, lưu dạng chữ giữ nguyên định dạng gốc, vd "3.1%".
    actual: Mapped[str | None] = mapped_column(Text)  # thực tế
    forecast: Mapped[str | None] = mapped_column(Text)  # dự báo
    previous: Mapped[str | None] = mapped_column(Text)  # kỳ trước
    impact: Mapped[str | None] = mapped_column(Text)  # đánh giá tác động, vd "tiêu cực"
    # Các coin liên quan, vd {"BTCUSDT", "SOLUSDT"}; mặc định mảng rỗng.
    symbols: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    created_at: Mapped[datetime] = _now()  # lúc bot ghi nhận tin


# =============================================================================
# settings — cài đặt người dùng đổi qua /settings
# =============================================================================
class Setting(Base):
    """Cài đặt runtime đổi qua /settings (ghi đè config mặc định)."""

    __tablename__ = "settings"

    # Dạng key–value, vd key="mode" value="high_winrate"; key="excluded" value=["PEPEUSDT"].
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)  # JSON nên lưu được mọi kiểu
    updated_at: Mapped[datetime] = mapped_column(
        TZ, nullable=False, server_default=func.now(), onupdate=func.now()
    )


# =============================================================================
# setup_status — tự tạm dừng setup khi hiệu quả kém
# =============================================================================
class SetupStatus(Base):
    """Trạng thái bật/tạm dừng từng setup theo expectancy trượt (SPEC §14)."""

    __tablename__ = "setup_status"
    __table_args__ = (enum_check("setup", Setup), enum_check("mode", Mode))

    # Khoá chính ghép (setup, mode): mỗi setup có trạng thái riêng cho từng chế độ.
    setup: Mapped[str] = mapped_column(Text, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, primary_key=True)
    # False = setup đang bị tạm dừng, Signal Engine không tạo tín hiệu từ setup này.
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # Lý do tạm dừng, vd "expectancy 30 lệnh gần nhất = −0.12R".
    paused_reason: Mapped[str | None] = mapped_column(Text)
    # Số lệnh đã đóng đang được tính (tối đa STATS__ROLLING_WINDOW = 30).
    rolling_n: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # Expectancy trượt (R trung bình/lệnh) trên `rolling_n` lệnh gần nhất; < 0 → tạm dừng.
    rolling_expectancy_r: Mapped[Decimal | None] = mapped_column(Numeric)
    updated_at: Mapped[datetime] = mapped_column(
        TZ, nullable=False, server_default=func.now(), onupdate=func.now()
    )
