"""State machine vòng đời tín hiệu (SPEC §7).

PENDING → ACTIVE → TP1_HIT → TP2_HIT → CLOSED; cùng STOPPED, CANCELLED, CUT, EXPIRED.
Mọi chuyển trạng thái ghi vào signal_events.
"""
