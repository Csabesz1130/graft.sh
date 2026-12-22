"""Exact binomial statistics for certificates. Standard library only."""
from __future__ import annotations

import math


def _binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p)."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    logs = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
            + i * math.log(p) + (n - i) * math.log1p(-p) for i in range(k + 1)]
    top = max(logs)
    return min(1.0, math.exp(top) * sum(math.exp(v - top) for v in logs))


def lower_bound(passed: int, total: int, confidence: float = 0.95) -> float:
    """One-sided Clopper-Pearson lower bound on the true pass rate.

    The largest p for which seeing `passed` or more passes out of `total` still has probability
    at most 1 - confidence. With every case passing this is (1 - confidence) ** (1 / total).
    """
    if total <= 0 or passed <= 0:
        return 0.0
    alpha = 1.0 - confidence
    if passed == total:
        return alpha ** (1.0 / total)
    lo, hi = 0.0, passed / total
    for _ in range(80):
        mid = (lo + hi) / 2
        # P(X >= passed | p = mid) grows with p; the bound is where it reaches alpha
        if 1.0 - _binom_cdf(passed - 1, total, mid) > alpha:
            hi = mid
        else:
            lo = mid
    return lo


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact sign test (McNemar's exact test) for paired outcomes.

    `wins` are cases only the new model passes, `losses` cases only the old one passes.
    Returns the p-value of the difference under "both models are equally good".
    """
    n = wins + losses
    if n == 0:
        return 1.0
    return min(1.0, 2.0 * _binom_cdf(min(wins, losses), n, 0.5))


def one_sided_loss_p(gained: int, lost: int) -> float:
    """One-sided exact McNemar p-value against degradation (H0: true loss <= 0).

    `gained` are cases only the grafted model passes; `lost` are cases only the plain base passes.
    """
    n = gained + lost
    if n <= 0 or lost <= 0:
        return 1.0
    return max(0.0, min(1.0, 1.0 - _binom_cdf(lost - 1, n, 0.5)))


def _tango_loss_p(gained: int, lost: int, total: int, margin: float) -> float:
    """One-sided paired p-value for H0: (pi_lost - pi_gained) <= margin (continuity-corrected Tango score)."""
    if total <= 0:
        return 1.0
    if abs(margin) < 1e-12:
        return one_sided_loss_p(gained, lost)
    obs = (lost - gained) / total
    if obs <= margin:
        return 1.0
    if margin >= 1.0:
        return 1.0
    if margin <= -1.0:
        return 0.0

    a = total - gained - lost
    lo = max(1e-15, -margin + 1e-15)
    hi = (1.0 - margin) / 2.0 - 1e-15
    if hi <= lo:
        theta = max(0.0, lo)
    else:
        for _ in range(64):
            mid = 0.5 * (lo + hi)
            grad = (
                -2.0 * a / max(1.0 - 2.0 * mid - margin, 1e-15)
                + lost / max(mid + margin, 1e-15)
                + gained / max(mid, 1e-15)
            )
            if grad > 0.0:
                lo = mid
            else:
                hi = mid
        theta = 0.5 * (lo + hi)

    var_num = max(2.0 * theta + margin - margin * margin, 1e-15)
    denom = math.sqrt(total * var_num)
    num = max(0.0, (lost - gained) - 0.5 - total * margin)
    z = num / denom
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def paired_loss_lower_bound(
    gained: int, lost: int, total: int, confidence: float = 0.95
) -> float:
    """One-sided lower confidence bound on true capability drop (base_rate - grafted_rate).

    Inverts the continuity-corrected Tango paired score test, aligned with exact one-sided McNemar
    at 0.0 so `bound > 0.0` iff `one_sided_loss_p(gained, lost) <= 1 - confidence`.
    """
    if total <= 0:
        return -1.0
    alpha = 1.0 - confidence
    obs = (lost - gained) / total
    if lost == 0 and gained == total:
        return -1.0

    # Check exact zero-margin boundary first to guarantee exact finite-sample agreement at margin=0
    p_at_zero = one_sided_loss_p(gained, lost)
    if p_at_zero > alpha:
        lo, hi = -1.0, 0.0
    else:
        lo, hi = 0.0, obs

    for _ in range(64):
        mid = 0.5 * (lo + hi)
        if _tango_loss_p(gained, lost, total, mid) <= alpha:
            lo = mid
        else:
            hi = mid
    return lo


def paired_loss_upper_bound(gained: int, lost: int, total: int, confidence: float = 0.95) -> float:
    """One-sided upper confidence bound on the same drop: a loss is a gain with the two models swapped."""
    return -paired_loss_lower_bound(lost, gained, total, confidence)


def loss_gate_fails(gained: int, lost: int, total: int, max_loss: float, confidence: float) -> bool:
    """The paired suite gate: whether the losses show, at `confidence`, a true drop above `max_loss`."""
    if max_loss == 0.0:
        return lost > gained and one_sided_loss_p(gained, lost) <= 1.0 - confidence
    return paired_loss_lower_bound(gained, lost, total, confidence) > max_loss


def upper_bound(failures: int, total: int, confidence: float = 0.95) -> float:
    """One-sided Clopper-Pearson upper bound on the true failure rate: with no failure in `total` trials this is
    1 - (1 - confidence) ** (1 / total), so 16 clean trials bound the rate at 17.1%, not at zero."""
    if total <= 0:
        return 1.0
    return 1.0 - lower_bound(total - failures, total, confidence)


def trials_for(target: float, confidence: float = 0.95) -> int:
    """How many trials, all clean, bound the failure rate at `target` or below: 59 for 5%, 299 for 1%."""
    if not 0.0 < target < 1.0:
        raise ValueError("target is a rate between 0 and 1")
    return math.ceil(math.log(1.0 - confidence) / math.log(1.0 - target) - 1e-12)
