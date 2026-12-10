"""Kosten van Claude-aanroepen (Anthropic Messages API) in euro's.

Prijzen in USD per miljoen tokens (bron: platform.claude.com/docs/en/about-claude/pricing,
peildatum 2026-12-10). Cache-schrijven = 1,25× invoer; cache-lezen zoals de prijslijst.
Web search: $10 per 1.000 zoekopdrachten; mislukte zoekopdrachten worden niet gefactureerd.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

D = Decimal
MTOK = D(1_000_000)
WEB_SEARCH_USD = D("0.01")
# Zoekresultaten tellen als invoertokens; ruime aanname per zoekopdracht voor de schatting.
EST_TOKENS_PER_SEARCH = 15_000


@dataclass(frozen=True)
class Price:
    input: Decimal
    output: Decimal
    cache_read: Decimal

    @property
    def cache_write(self) -> Decimal:
        return self.input * D("1.25")


PRICES_USD: dict[str, Price] = {
    "claude-sonnet-5-5": Price(D("2"), D("10"), D("0.10")),
    "claude-haiku-5-5": Price(D("0.10"), D("0.50"), D("0.01")),  # prompts ≤ 100K tokens
}


class UnknownModel(ValueError):
    pass


def _price(model: str) -> Price:
    if model not in PRICES_USD:
        raise UnknownModel(f"geen prijs bekend voor model '{model}'")
    return PRICES_USD[model]


def estimate_eur(model: str, est_input_tokens: int, max_output_tokens: int, max_web_searches: int,
                 usd_to_eur: Decimal) -> Decimal:
    """Bovengrens vóór de aanroep (de Budget Guard telt er nog zijn marge bij op)."""
    p = _price(model)
    tokens_in = est_input_tokens + max_web_searches * EST_TOKENS_PER_SEARCH
    usd = (D(tokens_in) * p.input + D(max_output_tokens) * p.output) / MTOK + max_web_searches * WEB_SEARCH_USD
    return usd * usd_to_eur


def actual_eur(model: str, usage: dict[str, Any], usd_to_eur: Decimal) -> Decimal:
    """Werkelijke kosten uit het `usage`-object van de API."""
    p = _price(model)

    def n(key: str) -> int:
        v = usage.get(key) or 0
        if not isinstance(v, int) or v < 0:
            raise ValueError(f"ongeldige usage.{key}: {v!r}")
        return v

    searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
    if not isinstance(searches, int) or searches < 0:
        raise ValueError(f"ongeldige web_search_requests: {searches!r}")
    usd = (D(n("input_tokens")) * p.input + D(n("output_tokens")) * p.output
           + D(n("cache_read_input_tokens")) * p.cache_read
           + D(n("cache_creation_input_tokens")) * p.cache_write) / MTOK + searches * WEB_SEARCH_USD
    return usd * usd_to_eur
