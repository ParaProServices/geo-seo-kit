"""Gap 4: Fail-closed spend, request-rate, and write-action guard for autonomous SEO/AEO runners."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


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

    def __post_init__(self) -> None:
        if self.max_budget_usd < 0:
            raise ValueError("max_budget_usd must be >= 0")
        if self.max_requests < 0:
            raise ValueError("max_requests must be >= 0")

    @property
    def max_cost_micros(self) -> int:
        return int(round(self.max_budget_usd * 1_000_000))

    @property
    def remaining_usd(self) -> float:
        return round(max(0, self.max_cost_micros - self.cost_micros_used) / 1_000_000, 6)

    def require_write(self, action: str) -> None:
        if not self.allow_write:
            raise WriteGuardError(
                f"Blocked write action '{action}': runner is fail-closed read-only (pass --allow-write to permit)."
            )

    def charge(self, *, action: str, cost_usd: float = 0.0, requests: int = 1, is_write: bool = False) -> None:
        if cost_usd < 0 or requests < 0:
            raise ValueError("cost_usd and requests must be >= 0")
        if is_write:
            self.require_write(action)
        add_micros = int(round(cost_usd * 1_000_000))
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
