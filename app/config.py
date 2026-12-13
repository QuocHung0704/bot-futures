"""Cấu hình tập trung. Mọi tham số giao dịch nằm ở đây (giá trị mặc định = SPEC §13).

Ghi đè bằng biến môi trường / .env; tham số lồng nhau dùng `__`, ví dụ:
    MODE=high_winrate
    RISK__RISK_PCT=0.5
    FILTERS__COOLDOWN_HOURS=6
"""

from datetime import date, time
from functools import lru_cache

from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.storage.enums import Mode, Timeframe


class ByModeFloat(BaseModel):
    """Giá trị khác nhau theo chế độ balanced / high_winrate.

    Lớp cụ thể (không generic) để Settings pickle được khi gửi sang tiến trình con.
    """

    balanced: float
    high_winrate: float

    def get(self, mode: Mode) -> float:
        return self.balanced if mode is Mode.BALANCED else self.high_winrate


class UniverseCfg(BaseModel):
    top_n_by_volume: int = 80
    min_volume_24h_usd: float = 20_000_000
    max_spread_pct: float = 0.05  # spread bid/ask tối đa (%)
    quote: str = "USDT"


class TimeframesCfg(BaseModel):
    htf_filter: Timeframe = Timeframe.D1
    trend: Timeframe = Timeframe.H4
    setup: Timeframe = Timeframe.H1
    trigger: Timeframe = Timeframe.M15


class BollingerCfg(BaseModel):
    length: int = 20
    std: float = 2.0


class IndicatorsCfg(BaseModel):
    ema: tuple[int, int, int] = (34, 89, 200)
    rsi: int = 14
    macd: tuple[int, int, int] = (12, 26, 9)
    adx: int = 14
    atr: int = 14
    bb: BollingerCfg = BollingerCfg()
    volume_sma: int = 20
    volume_zscore_window: int = 20
    swing_fractal: int = 3  # swing chỉ được xác nhận sau N nến bên phải
    fib_zone: tuple[float, float] = (0.5, 0.618)  # vùng pullback Fibonacci


class FiltersCfg(BaseModel):
    adx_min: ByModeFloat = ByModeFloat(balanced=20, high_winrate=25)
    btc_max_against_1h_pct: float = 2.0
    news_blackout_min: int = 30
    # R:R tối thiểu tới TP2, theo chế độ (khớp TP2 của từng chế độ: 2R / 1.5R).
    min_rr_tp2: ByModeFloat = ByModeFloat(balanced=2.0, high_winrate=1.5)
    max_sl_atr: float = 3.0
    cooldown_hours: float = 4
    # Loại lệnh có chi phí ước tính khứ hồi (2 × phí taker + 2 × trượt giá) vượt ngưỡng này
    # tính theo R. None = không lọc.
    max_cost_r: float | None = None


class MinScoreCfg(BaseModel):
    balanced: int = 70
    high_winrate: int = 80
    chase: int = 75


class ScorePoints(BaseModel):
    """Điểm từng tiêu chí con của bảng điểm SPEC §5.2 (tổng tối đa = 100)."""

    # Sức mạnh xu hướng 4H (20)
    trend_alignment: int = 8  # EMA34 > EMA89 > EMA200 (SHORT: ngược lại)
    trend_ema_slope: int = 4  # EMA89 4H dốc theo hướng lệnh
    trend_adx_strong: int = 8  # ADX 4H > adx_strong
    trend_adx_ok: int = 4  # ADX 4H trong [adx_min, adx_strong]
    adx_strong: float = 25
    # Chất lượng vùng vào (20)
    zone_ema: int = 8  # pullback chạm vùng EMA34–EMA89 1H
    zone_fib: int = 6  # pullback chạm vùng Fibonacci 1H
    zone_structure: int = 6  # cấu trúc HH-HL (SHORT: LH-LL) 1H còn nguyên
    # Động lượng trigger (15)
    momentum_rsi: int = 7  # RSI 1H hồi về vùng 40–50 (SHORT: 50–60)
    momentum_macd: int = 8  # MACD histogram 15m đổi chiều
    momentum_engulfing_only: int = 4  # chỉ có nến engulfing, MACD chưa đổi chiều
    # Volume (15)
    volume_trigger_strong: int = 8  # nến trigger ≥ volume_strong_mult × SMA20
    volume_trigger_ok: int = 5  # nến trigger > SMA20
    volume_strong_mult: float = 1.5
    volume_pullback_quiet: int = 7  # nhịp hồi 1H volume dưới SMA20
    # Phái sinh (15) — backtest không có dữ liệu → bỏ và quy về thang 100
    deriv_oi: int = 8  # OI 4h tăng cùng chiều giá
    deriv_funding_low: int = 7  # funding cùng chiều lệnh < funding_low_pct
    deriv_funding_ok: int = 4  # funding cùng chiều lệnh < anomaly.funding_extreme_pct
    funding_low_pct: float = 0.01
    # Đồng thuận thị trường (10)
    market_btc_trend: int = 5  # BTC 4H cùng xu hướng
    market_rel_strength: int = 5  # coin mạnh hơn BTC 24h (SHORT: yếu hơn)
    # Khoảng trống tới TP (5)
    room_clear: int = 5  # không có swing 1H/4H chắn giữa entry và TP2
    room_after_tp1: int = 2  # có vật cản nhưng nằm sau TP1


class ScoringCfg(BaseModel):
    min_score: MinScoreCfg = MinScoreCfg()
    grade_a_min: int = 80
    points: ScorePoints = ScorePoints()

    @property
    def derivatives_weight(self) -> int:
        """Điểm tối đa phần Phái sinh. Backtest bỏ phần này: điểm × 100 / (100 − weight)."""
        return self.points.deriv_oi + self.points.deriv_funding_low


class TrendPullbackCfg(BaseModel):
    """Tham số setup Trend pullback (SPEC §4.1). Luật viết cho LONG, SHORT đối xứng."""

    pullback_lookback_1h: int = 3  # xét pullback trong N nến 1H gần nhất
    rsi_pullback: tuple[float, float] = (40, 50)  # RSI 1H hồi về vùng này (SHORT: 50–60)
    rsi_block: float = 75  # không LONG nếu RSI 1H > 75 (SHORT: < 25)
    ema_slope_lookback_4h: int = 5  # độ dốc EMA89 4H so với N nến trước
    strength_lookback_15m: int = 96  # 24h = 96 nến 15m, so sức mạnh với BTC
    # Điều kiện vào lệnh bổ sung (mặc định tắt = đúng SPEC gốc; bật để thử tăng winrate)
    require_1d_trend: bool = False  # 1D cùng xu hướng
    require_btc_trend: bool = False  # BTC 4H cùng xu hướng
    require_ema_and_fib: bool = False  # pullback chạm CẢ vùng EMA và vùng Fibonacci
    macd_trigger_only: bool = False  # chỉ nhận trigger MACD, bỏ engulfing đơn lẻ
    require_reclaim_ema_fast: bool = False  # nến trigger đóng lại trên EMA nhanh 1H (SHORT: dưới)


class StrategiesCfg(BaseModel):
    trend_pullback: TrendPullbackCfg = TrendPullbackCfg()


class RiskCfg(BaseModel):
    risk_pct: float = 1.0
    chase_risk_pct: float = 0.5


class EntryCfg(BaseModel):
    zone_atr: float = 0.2
    expiry_1h_candles: int = 4


class SlCfg(BaseModel):
    buffer_atr: ByModeFloat = ByModeFloat(balanced=0.3, high_winrate=0.5)
    # Khoảng SL tối thiểu theo ATR(1H): nếu swing quá gần, nới SL ra mức này (R lớn hơn →
    # chi phí theo R nhỏ hơn). balanced 0 = không áp dụng.
    min_atr: ByModeFloat = ByModeFloat(balanced=0.0, high_winrate=2.0)


class TpProfile(BaseModel):
    tp1_r: float
    tp1_close: float
    tp2_r: float
    tp2_close: float | None = None
    tp3_r: float | None = None


class TrailingCfg(BaseModel):
    ema: int = 34
    timeframe: Timeframe = Timeframe.H1
    chandelier_atr: float = 3.0


class TpCfg(BaseModel):
    balanced: TpProfile = TpProfile(tp1_r=1.0, tp1_close=0.4, tp2_r=2.0, tp2_close=0.3, tp3_r=3.0)
    # high_winrate: SPEC không ghi % chốt ở TP2 → mặc định 30% (50/30/20), phần còn lại trailing.
    high_winrate: TpProfile = TpProfile(tp1_r=0.7, tp1_close=0.5, tp2_r=1.5, tp2_close=0.3)
    trailing: TrailingCfg = TrailingCfg()

    def get(self, mode: Mode) -> TpProfile:
        return self.balanced if mode is Mode.BALANCED else self.high_winrate


class ChaseCfg(BaseModel):
    enabled: bool = True  # tự tắt ở high_winrate, xem Settings.chase_enabled
    validity_min: int = 5
    price_band_atr_15m: float = 0.3
    max_sl_atr_1h: float = 1.5
    volume_mult: float = 2.0
    max_dist_ema34_atr_15m: float = 2.0
    rsi_max_long: float = 80
    rsi_min_short: float = 20
    funding_max_pct: float = 0.05
    # BTC không được đi ngược lệnh quá mức này trong 1h (LONG: BTC giảm, SHORT: BTC tăng).
    btc_max_move_1h_pct: float = 1.0


class AnomalyCfg(BaseModel):
    shock_candle_atr_15m: float = 2.0
    shock_candle_immediate_atr_15m: float = 3.0
    volume_zscore: float = 3.0
    btc_move_15m_pct: float = 1.5
    oi_drop_1h_pct: float = 5.0
    funding_extreme_pct: float = 0.05
    spread_mult: float = 3.0
    dedup_window_min: int = 30
    cut_reminder_min: int = 5


class NewsCfg(BaseModel):
    daily_digest_local: time = time(7, 0)
    pre_alert_min: int = 60
    pre_action_min: int = 15
    btc_reaction_pct: float = 1.0
    btc_reaction_window_min: int = 5


class StatsCfg(BaseModel):
    rolling_window: int = 30  # tự tạm dừng setup nếu expectancy trượt < 0


class DataCfg(BaseModel):
    """Thu thập dữ liệu: lịch sử cho backtest và job định kỳ."""

    history_start: date = date(2024, 12, 1)  # đầu giai đoạn backtest
    warmup_months_daily: int = 7  # tải 1D lùi thêm để EMA200 1D đủ dữ liệu
    warmup_months_intraday: int = 2  # tải 15m/1h/4h lùi thêm (EMA200 4H ≈ 34 ngày)
    universe_window_days: int = 30  # volume trung bình N ngày trước tháng để xếp hạng
    download_concurrency: int = 8  # số file tải song song từ data.binance.vision
    derivatives_interval_min: int = 5  # chu kỳ lấy OI/funding/mark price
    universe_refresh_utc: time = time(0, 5)  # giờ UTC cập nhật universe + bù nến hằng ngày


class CostsCfg(BaseModel):
    """Chi phí giao dịch (%), dùng cho backtest và tính result_r khi chạy thật."""

    taker_pct: float = 0.05  # Binance USD-M VIP0
    maker_pct: float = 0.02
    slippage_pct: tuple[float, float] = (0.05, 0.1)  # mỗi chiều (backtest chạy cả 2 mức)
    # Backtest không có lịch sử funding → giả định trả 0.01%/8h cho mọi lệnh (bảo thủ).
    funding_pct_8h: float = 0.01


class ExitsCfg(BaseModel):
    """Luật cắt lệnh khi phá cấu trúc (SPEC §8), dùng chung backtest và Position Monitor."""

    cut_15m_swing: bool = True  # 15m đóng dưới đáy swing 15m sau entry + dưới EMA nhanh 1H
    cut_1h_ema_mid: bool = True  # nến 1H đóng dưới EMA giữa 1H
    cut_1h_swing: bool = True  # nến 1H đóng dưới swing 1H tạo setup


class LiveCfg(BaseModel):
    """Chạy realtime: WebSocket, số nến giữ trong RAM (đủ warmup EMA200 mỗi khung)."""

    # Stream thị trường futures (URL cũ .../stream kết nối được nhưng không gửi dữ liệu)
    ws_url: str = "wss://fstream.binance.com/market/stream"
    ws_silence_s: float = 30  # không nhận tin nào trong N giây → coi như hỏng, kết nối lại
    ws_max_backoff_s: float = 60
    bars_15m: int = 700
    bars_1h: int = 500
    bars_4h: int = 450
    bars_1d: int = 260
    batch_wait_s: float = 10  # chờ nến các cặp cùng mốc đóng trước khi xét tín hiệu
    alert_ws_down_s: float = 120  # mất WebSocket lâu hơn → cảnh báo
    alert_stale_candle_min: float = 20  # không có nến 15m mới lâu hơn → cảnh báo
    heartbeat_file: str = ""  # rỗng = <thư mục tạm>/botfuturestrend.heartbeat (healthcheck)


class BotCfg(BaseModel):
    # Paper trading: mọi tin tín hiệu có nhãn THỬ NGHIỆM. Tắt khi strategy đã qua cổng GĐ1.
    paper_mode: bool = True
    daily_report_local: time = time(7, 0)  # giờ VN gửi báo cáo ngày hôm trước


class BacktestCfg(BaseModel):
    structure_exits: bool = True  # cắt lệnh khi phá cấu trúc (SPEC §8) như khi chạy thật
    walk_forward_split: float = 0.7  # 70% đầu in-sample, 30% sau out-of-sample
    gate_expectancy_r: float = 0.2  # cổng qua giai đoạn 1 (trên phần out-of-sample)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        env_ignore_empty=True,  # `KEY=` trống trong .env coi như chưa đặt
        extra="ignore",
    )

    # Hạ tầng
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_allowed_chat_id: int | None = None
    exchange: str = "binanceusdm"
    database_url: str = "postgresql+asyncpg://trendguard:trendguard@127.0.0.1:5433/trendguard"
    redis_url: str = "redis://127.0.0.1:6379/0"
    sentry_dsn: str | None = None
    log_level: str = "INFO"

    # Giao dịch
    mode: Mode = Mode.BALANCED
    tz_display: str = "Asia/Ho_Chi_Minh"
    universe: UniverseCfg = UniverseCfg()
    timeframes: TimeframesCfg = TimeframesCfg()
    indicators: IndicatorsCfg = IndicatorsCfg()
    filters: FiltersCfg = FiltersCfg()
    scoring: ScoringCfg = ScoringCfg()
    strategies: StrategiesCfg = StrategiesCfg()
    risk: RiskCfg = RiskCfg()
    entry: EntryCfg = EntryCfg()
    sl: SlCfg = SlCfg()
    tp: TpCfg = TpCfg()
    chase: ChaseCfg = ChaseCfg()
    anomaly: AnomalyCfg = AnomalyCfg()
    news: NewsCfg = NewsCfg()
    stats: StatsCfg = StatsCfg()
    costs: CostsCfg = CostsCfg()
    data: DataCfg = DataCfg()
    exits: ExitsCfg = ExitsCfg()
    live: LiveCfg = LiveCfg()
    bot: BotCfg = BotCfg()
    backtest: BacktestCfg = BacktestCfg()

    # Giá trị theo chế độ hiện tại
    @property
    def adx_min(self) -> float:
        return self.filters.adx_min.get(self.mode)

    @property
    def min_rr_tp2(self) -> float:
        return self.filters.min_rr_tp2.get(self.mode)

    @property
    def min_score(self) -> int:
        return getattr(self.scoring.min_score, self.mode.value)

    @property
    def sl_buffer_atr(self) -> float:
        return self.sl.buffer_atr.get(self.mode)

    @property
    def tp_profile(self) -> TpProfile:
        return self.tp.get(self.mode)

    @property
    def chase_enabled(self) -> bool:
        return self.chase.enabled and self.mode is Mode.BALANCED


@lru_cache
def get_settings() -> Settings:
    return Settings()
