"""Bayesian Knowledge Tracing + Knowledge Score + Ebbinghaus retention."""
import math
from datetime import UTC, datetime

# BKT default parameters (per engineering spec)
P_SLIP = 0.10    # P(wrong | knows)
P_GUESS = 0.20   # P(right | doesn't know)
P_LEARN = 0.30   # P(transition: not know → knows) per attempt


def bkt_update(p_known: float, correct: bool) -> float:
    """Update P(knows) after one attempt using Bayesian Knowledge Tracing."""
    p = max(0.0, min(1.0, p_known))
    if correct:
        p_obs = (1 - P_SLIP) * p + P_GUESS * (1 - p)
        posterior = (1 - P_SLIP) * p / p_obs if p_obs > 0 else p
    else:
        p_obs = P_SLIP * p + (1 - P_GUESS) * (1 - p)
        posterior = P_SLIP * p / p_obs if p_obs > 0 else p
    # Apply learning transition: P(L_t) = P(L_t-1|obs) + (1 - P(L_t-1|obs)) * P_LEARN
    return posterior + (1 - posterior) * P_LEARN


def ebbinghaus(last_review_iso: str | None, stability: float = 1.0) -> float:
    """Retention R(t) = e^(-t/S), where t = days since last review, S = stability."""
    if not last_review_iso:
        return 0.0
    try:
        last = datetime.fromisoformat(last_review_iso.replace("Z", "+00:00"))
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
    except Exception:
        return 0.0
    t = (datetime.now(UTC) - last).total_seconds() / 86400.0
    return round(math.exp(-t / max(stability, 0.1)), 4)


def knowledge_score(C: float, R: float, A: float) -> float:
    """K = 0.4·C + 0.35·R + 0.25·A  (comprehension, retention, application)."""
    return round(
        0.4 * max(0.0, min(1.0, C))
        + 0.35 * max(0.0, min(1.0, R))
        + 0.25 * max(0.0, min(1.0, A)),
        4,
    )
