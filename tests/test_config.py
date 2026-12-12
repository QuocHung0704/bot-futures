import pytest

from app.config import Settings
from app.storage.enums import Mode, Timeframe


def test_defaults_match_spec(settings: Settings) -> None:
    assert settings.mode is Mode.BALANCED
    assert settings.indicators.ema == (34, 89, 200)
    assert settings.indicators.macd == (12, 26, 9)
    assert settings.universe.min_volume_24h_usd == 20_000_000
    assert settings.timeframes.trigger is Timeframe.M15
    assert settings.filters.cooldown_hours == 4
    assert settings.risk.risk_pct == 1.0
    assert settings.risk.chase_risk_pct == 0.5
    assert settings.universe.max_spread_pct == 0.05
    assert settings.chase.btc_max_move_1h_pct == 1.0
    assert settings.scoring.derivatives_weight == 15
    assert settings.costs.taker_pct == 0.05
    assert settings.costs.maker_pct == 0.02
    assert settings.costs.slippage_pct == (0.05, 0.1)


def test_balanced_mode_values(settings: Settings) -> None:
    assert settings.adx_min == 20
    assert settings.min_score == 70
    assert settings.sl_buffer_atr == 0.3
    tp = settings.tp_profile
    assert (tp.tp1_r, tp.tp1_close, tp.tp2_r, tp.tp3_r) == (1.0, 0.4, 2.0, 3.0)
    assert settings.chase_enabled is True


def test_high_winrate_mode_values() -> None:
    s = Settings(_env_file=None, mode=Mode.HIGH_WINRATE)
    assert s.adx_min == 25
    assert s.min_score == 80
    assert s.sl_buffer_atr == 0.5
    assert s.tp_profile.tp1_r == 0.7
    assert s.chase_enabled is False  # lệnh đuổi tắt ở high_winrate


def test_env_override_nested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODE", "high_winrate")
    monkeypatch.setenv("RISK__RISK_PCT", "0.5")
    monkeypatch.setenv("FILTERS__COOLDOWN_HOURS", "6")
    s = Settings(_env_file=None)
    assert s.mode is Mode.HIGH_WINRATE
    assert s.risk.risk_pct == 0.5
    assert s.risk.chase_risk_pct == 0.5
    assert s.filters.cooldown_hours == 6
