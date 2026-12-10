"""Mock-provider voor tests en dry-runs. Kost niets, doet niets extern."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ..policy import Policy
from .base import Provider, ProviderResult


class MockProvider(Provider):
    def __init__(self, name: str = "mock", cost_eur: Decimal = Decimal("0"),
                 fail_with: Exception | None = None, charged_on_fail: Decimal | None = None):
        self.name = name
        self.cost_eur = Decimal(cost_eur)
        self.fail_with = fail_with
        self._charged_on_fail = charged_on_fail
        self.calls = 0

    def estimate_cost_eur(self, model: str, request: dict[str, Any], policy: Policy) -> Decimal:
        return self.cost_eur

    def execute(self, model: str, request: dict[str, Any]) -> ProviderResult:
        self.calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        return ProviderResult(output={"echo": request}, actual_cost_eur=self.cost_eur)

    def charged_on_failure(self, model, request, error) -> Decimal | None:  # noqa: ANN001
        return self._charged_on_fail
