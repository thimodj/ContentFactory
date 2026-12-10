"""Provider-interface. Iedere betaalde dienst (Claude, Higgsfield, fal, ElevenLabs, Upload-Post)
krijgt een adapter die dit implementeert. Adapters worden uitsluitend via de Gateway aangeroepen."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..policy import Policy


@dataclass
class ProviderResult:
    output: Any
    actual_cost_eur: Decimal | None = None  # None = onbekend → schatting wordt afgerekend
    input_tokens: int | None = None
    output_tokens: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class Provider(ABC):
    name: str

    @abstractmethod
    def estimate_cost_eur(self, model: str, request: dict[str, Any], policy: Policy) -> Decimal:
        """Conservatieve schatting vóór de call (de Guard telt er nog een marge bij op)."""

    @abstractmethod
    def execute(self, model: str, request: dict[str, Any]) -> ProviderResult:
        """Voer de betaalde aanroep uit."""

    def charged_on_failure(self, model: str, request: dict[str, Any], error: Exception) -> Decimal | None:
        """Wat kost een mislukte call? Decimal('0') = zeker gratis (reservering vrijgeven).
        None = onbekend → reservering blijft staan en telt mee (conservatief)."""
        return None
