"""Paid Call Gateway — de énige weg naar betaalde diensten.

Volgorde per aanroep: schatten → Budget Guard reserveert → uitvoeren → afrekenen/vrijgeven → loggen.
Weigert de Guard, dan wordt de provider nooit aangeroepen.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import Engine

from .agentlog import log_action
from .budget import BudgetDenied, BudgetGuard, PolicyLoader
from .money import to_micros
from .providers.base import Provider, ProviderResult


class PaidCallGateway:
    def __init__(self, engine: Engine, guard: BudgetGuard, policy_loader: PolicyLoader,
                 providers: dict[str, Provider]):
        self._engine = engine
        self._guard = guard
        self._load_policy = policy_loader
        self._providers = providers

    def call(self, provider: str, model: str, request: dict[str, Any], *,
             agent: str, job_id: str | None = None, purpose: str = "") -> ProviderResult:
        if provider not in self._providers:
            raise KeyError(f"geen adapter geregistreerd voor provider '{provider}'")
        adapter = self._providers[provider]
        policy, _ = self._load_policy()
        estimate = Decimal(adapter.estimate_cost_eur(model, request, policy))

        base = dict(job_id=job_id, provider=provider, model=model)
        try:
            res = self._guard.reserve(provider, model, estimate, job_id=job_id, purpose=purpose)
        except BudgetDenied as e:
            log_action(self._engine, agent, f"paid_call:{purpose}", outcome="denied",
                       detail={"reason": str(e.reason), "message": str(e), "estimate_eur": estimate}, **base)
            raise

        try:
            result = adapter.execute(model, request)
        except Exception as err:
            charged = adapter.charged_on_failure(model, request, err)
            if charged is None:
                note = "call mislukt; kosten onbekend → reservering blijft staan (telt mee)"
            elif charged == 0:
                self._guard.release(res.id, note=f"call mislukt, niet gefactureerd: {err!r}"[:500])
                note = "vrijgegeven"
            else:
                self._guard.settle(res.id, charged, note=f"call mislukt maar gefactureerd: {err!r}"[:500])
                note = "afgerekend ondanks fout"
            log_action(self._engine, agent, f"paid_call:{purpose}", outcome="error",
                       detail={"error": repr(err), "ledger": note, "reservation": res.id}, **base)
            raise

        actual = result.actual_cost_eur if result.actual_cost_eur is not None else estimate
        self._guard.settle(res.id, actual)
        log_action(self._engine, agent, f"paid_call:{purpose}", outcome="ok",
                   input_tokens=result.input_tokens, output_tokens=result.output_tokens,
                   cost_micros=to_micros(actual), detail={"reservation": res.id}, **base)
        return result
