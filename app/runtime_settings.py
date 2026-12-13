"""Cài đặt đổi lúc chạy qua /settings, lưu bảng `settings`, ghi đè lên config mặc định.

Chỉ cho phép một số key; coin loại trừ lưu ở cột `symbols.excluded`.
"""

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.storage.enums import Mode
from app.storage.models import Setting, Symbol

ALLOWED = {"mode", "risk_pct", "min_score", "paused"}


def parse_value(key: str, raw: str) -> Any:
    """Kiểm tra và chuyển giá trị người dùng gõ. Sai → ValueError (thông báo tiếng Việt)."""
    raw = raw.strip().lower()
    if key == "mode":
        return Mode(raw).value
    if key == "risk_pct":
        v = float(raw.replace("%", ""))
        if not 0.05 <= v <= 5:
            raise ValueError("rủi ro phải trong 0.05–5%")
        return v
    if key == "min_score":
        v = int(raw)
        if not 50 <= v <= 100:
            raise ValueError("điểm tối thiểu phải trong 50–100")
        return v
    if key == "paused":
        return raw in ("1", "true", "on", "yes")
    raise ValueError(f"không hỗ trợ key {key}")


def apply(settings: Settings, overrides: dict[str, Any]) -> Settings:
    """Settings mới với các giá trị runtime (không đổi object gốc)."""
    s = settings
    if "mode" in overrides:
        s = s.model_copy(update={"mode": Mode(overrides["mode"])})
    if "risk_pct" in overrides:
        s = s.model_copy(
            update={"risk": s.risk.model_copy(update={"risk_pct": overrides["risk_pct"]})}
        )
    if "min_score" in overrides:
        ms = s.scoring.min_score.model_copy(update={s.mode.value: overrides["min_score"]})
        s = s.model_copy(update={"scoring": s.scoring.model_copy(update={"min_score": ms})})
    return s


async def load(s: AsyncSession) -> dict[str, Any]:
    rows = (await s.execute(select(Setting.key, Setting.value))).all()
    return {k: v for k, v in rows if k in ALLOWED}


async def save(s: AsyncSession, key: str, value: Any) -> None:
    if key not in ALLOWED:
        raise ValueError(f"không hỗ trợ key {key}")
    stmt = insert(Setting).values(key=key, value=value)
    await s.execute(stmt.on_conflict_do_update(
        index_elements=[Setting.key], set_={"value": stmt.excluded.value, "updated_at": func.now()}
    ))  # fmt: skip


async def set_excluded(s: AsyncSession, symbol: str, excluded: bool) -> bool:
    """Đánh dấu loại trừ/bỏ loại trừ một coin. Trả False nếu không có coin đó."""
    res = await s.execute(update(Symbol).where(Symbol.symbol == symbol).values(excluded=excluded))
    return (res.rowcount or 0) > 0


async def excluded_symbols(s: AsyncSession) -> list[str]:
    q = select(Symbol.symbol).where(Symbol.excluded.is_(True)).order_by(Symbol.symbol)
    return list((await s.execute(q)).scalars())
