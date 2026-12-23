"""Gap 4: Fail-closed spend, request-rate, and write-action guard for autonomous SEO/AEO runners."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Any


def _usd(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite number >= 0")
    return value


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0")
    return value


def _micros(usd: float, rounding: str) -> int:
    # Caps round down and charges round up, so rounding can never add headroom.
    # Evaluate inside a private high-precision context so ambient Decimal precision cannot skew caps.
    with localcontext() as ctx:
        ctx.prec = 28
        return int((Decimal(str(usd)) * 1_000_000).to_integral_value(rounding=rounding))


class BudgetExceededError(RuntimeError):
    """Raised when an operation would exceed configured USD spend or request caps."""


class WriteGuardError(PermissionError):
    """Raised when an external mutation is attempted without explicit --allow-write approval."""


@dataclass
class SpendGuard:
    """Enforces deterministic cost (micro-USD), request count, and read-only mutation caps."""

    max_budget_usd: float = 0.0
    max_requests: int = 0
    allow_write: bool = False
    cost_micros_used: int = 0
    requests_used: int = 0
    ledger: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        _usd(self.max_budget_usd, "max_budget_usd")
        _count(self.max_requests, "max_requests")
        _count(self.cost_micros_used, "cost_micros_used")
        _count(self.requests_used, "requests_used")
        if not isinstance(self.allow_write, bool):
            raise ValueError("allow_write must be a boolean")

    @property
    def max_cost_micros(self) -> int:
        return _micros(self.max_budget_usd, ROUND_FLOOR)

    @property
    def remaining_usd(self) -> float:
        return round(max(0, self.max_cost_micros - self.cost_micros_used) / 1_000_000, 6)

    def require_write(self, action: str) -> None:
        if not self.allow_write:
            raise WriteGuardError(
                f"Blocked write action '{action}': runner is fail-closed read-only (pass --allow-write to permit)."
            )

    def charge(self, *, action: str, cost_usd: float = 0.0, requests: int = 1, is_write: bool = False) -> None:
        _usd(cost_usd, "cost_usd")
        _count(requests, "requests")
        if is_write:
            self.require_write(action)
        add_micros = _micros(cost_usd, ROUND_CEILING)
        # Check-then-commit under one lock, so concurrent callers cannot both pass the cap check.
        with self._lock:
            if self.max_requests > 0 and (self.requests_used + requests) > self.max_requests:
                raise BudgetExceededError(
                    f"Request cap exceeded for '{action}': {self.requests_used + requests} > {self.max_requests}"
                )
            if (self.cost_micros_used + add_micros) > self.max_cost_micros:
                raise BudgetExceededError(
                    f"Spend cap exceeded for '{action}': "
                    f"${(self.cost_micros_used + add_micros) / 1_000_000:.4f} > ${self.max_budget_usd:.4f}"
                )
            self.requests_used += requests
            self.cost_micros_used += add_micros
            self.ledger.append(
                {
                    "action": action,
                    "cost_micros": add_micros,
                    "requests": requests,
                    "is_write": is_write,
                }
            )

    def reconcile(self, *, action: str, additional_cost_usd: float) -> None:
        """Record an already-incurred post-reply cost overage without double-counting requests."""
        _usd(additional_cost_usd, "additional_cost_usd")
        add_micros = _micros(additional_cost_usd, ROUND_CEILING)
        if add_micros == 0:
            return
        with self._lock:
            self.cost_micros_used += add_micros
            self.ledger.append(
                {
                    "action": action,
                    "cost_micros": add_micros,
                    "requests": 0,
                    "is_write": False,
                }
            )

    def summary(self) -> dict[str, Any]:
        return {
            "max_budget_usd": self.max_budget_usd,
            "max_cost_micros": self.max_cost_micros,
            "cost_micros_used": self.cost_micros_used,
            "cost_usd_used": round(self.cost_micros_used / 1_000_000, 6),
            "remaining_usd": self.remaining_usd,
            "max_requests": self.max_requests,
            "requests_used": self.requests_used,
            "allow_write": self.allow_write,
            "events": len(self.ledger),
        }
