from __future__ import annotations

MAX_DAILY_LOSS_PCT = 3.0      # Kill Switch: halt trading if daily loss exceeds 3%
MAX_POSITION_PCT = 10.0       # Hard cap: single trade <= 10% of portfolio
DEFAULT_STOP_LOSS_PCT = 2.0   # Default Stop Loss % for every trade


def check_risk_limits(
    balance_thb: float,
    daily_pnl_thb: float,
    requested_amount_thb: float,
    initial_capital_thb: float = 1000.0,
) -> tuple[bool, float, str]:
    """
    Validates hard capital protection rules before placing an order:
    1. Daily loss Kill Switch (-3.0% of initial capital)
    2. Position size cap (<= 10.0% of current balance)
    Returns (allowed, capped_amount_thb, reason).
    """
    if initial_capital_thb > 0:
        daily_loss_pct = (daily_pnl_thb / initial_capital_thb) * 100.0
        if daily_loss_pct <= -MAX_DAILY_LOSS_PCT:
            return (
                False,
                0.0,
                f"KILL SWITCH: Daily loss {daily_loss_pct:.2f}% exceeded -{MAX_DAILY_LOSS_PCT:.1f}% limit.",
            )

    if balance_thb <= 0 or requested_amount_thb <= 0:
        return False, 0.0, "Rejected: Non-positive balance or order size."

    max_allowed = round(balance_thb * (MAX_POSITION_PCT / 100.0), 2)
    capped = round(min(requested_amount_thb, max_allowed), 2)
    if capped <= 0:
        return False, 0.0, "Rejected: Capped position size is 0 THB."

    return True, capped, "OK"


def calculate_stop_loss(
    entry_price: float,
    side: str,
    stop_loss_pct: float = DEFAULT_STOP_LOSS_PCT,
) -> float:
    """Calculates the exact Stop Loss price for BUY or SELL."""
    sl_pct = stop_loss_pct if stop_loss_pct > 0 else DEFAULT_STOP_LOSS_PCT
    rate = sl_pct / 100.0
    if side.upper() == "BUY":
        return round(entry_price * (1.0 - rate), 2)
    return round(entry_price * (1.0 + rate), 2)
