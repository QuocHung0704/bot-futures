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


class ByMode[T](BaseModel):
    """Giá trị khác nhau theo chế độ balanced / high_winrate."""

    balanced: T
    high_winrate: T

    def get(self, mode: Mode) -> T:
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
    adx_min: ByMode[float] = ByMode[float](balanced=20, high_winrate=25)
    btc_max_against_1h_pct: float = 2.0
    news_blackout_min: int = 30
    min_rr_tp2: float = 2.0
    max_sl_atr: float = 3.0
    cooldown_hours: float = 4


class MinScoreCfg(BaseModel):
    balanced: int = 70
    high_winrate: int = 80
    chase: int = 75


class ScoringCfg(BaseModel):
    min_score: MinScoreCfg = MinScoreCfg()
    grade_a_min: int = 80
    # Trọng số thành phần "Phái sinh" (OI, funding). Backtest không có OI lịch sử nên bỏ
    # thành phần này và quy điểm về thang 100: điểm × 100 / (100 − derivatives_weight).
    derivatives_weight: int = 15


class RiskCfg(BaseModel):
    risk_pct: float = 1.0
    chase_risk_pct: float = 0.5


class EntryCfg(BaseModel):
    zone_atr: float = 0.2
    expiry_1h_candles: int = 4


class SlCfg(BaseModel):
    buffer_atr: ByMode[float] = ByMode[float](balanced=0.3, high_winrate=0.5)
    min_atr_high_winrate: float = 2.0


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
    high_winrate: TpProfile = TpProfile(tp1_r=0.7, tp1_close=0.5, tp2_r=1.5)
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

    # Giá trị theo chế độ hiện tại
    @property
    def adx_min(self) -> float:
        return self.filters.adx_min.get(self.mode)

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
