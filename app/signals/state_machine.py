"""Bảng chuyển trạng thái hợp lệ của tín hiệu (SPEC §7)."""

from app.storage.enums import SignalState

S = SignalState

TRANSITIONS: dict[SignalState, frozenset[SignalState]] = {
    S.PENDING: frozenset({S.ACTIVE, S.CANCELLED, S.EXPIRED}),
    S.ACTIVE: frozenset({S.TP1_HIT, S.STOPPED, S.CUT}),
    S.TP1_HIT: frozenset({S.TP2_HIT, S.STOPPED, S.CUT}),
    S.TP2_HIT: frozenset({S.CLOSED, S.CUT}),
    # Trạng thái cuối: không chuyển tiếp
    S.CLOSED: frozenset(),
    S.STOPPED: frozenset(),
    S.CANCELLED: frozenset(),
    S.CUT: frozenset(),
    S.EXPIRED: frozenset(),
}

# Bậc trung gian có thể bị "nhảy qua" trong cùng một lần cập nhật giá (vd chạm TP1 rồi TP2
# trong cùng một nến). Bảng TRANSITIONS vẫn được kiểm từng bước một.


class InvalidTransition(ValueError):
    pass


def can_transition(src: SignalState, dst: SignalState) -> bool:
    return dst in TRANSITIONS[src]


def check_transition(src: SignalState, dst: SignalState) -> None:
    if not can_transition(src, dst):
        raise InvalidTransition(f"Không được chuyển {src.value} → {dst.value}")


def is_terminal(state: SignalState) -> bool:
    return not TRANSITIONS[state]
