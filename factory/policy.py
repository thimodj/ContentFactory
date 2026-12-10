"""Productiebeleid laden en valideren.

Het beleid is read-only voor de code: er bestaat bewust geen functie om het te schrijven.
Alleen de eigenaar wijzigt config/policy.yaml.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import POLICY_PATH


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FxPolicy(_Frozen):
    usd_to_eur: Decimal = Field(gt=0)


class BudgetPolicy(_Frozen):
    monthly_cap_eur: Decimal = Field(ge=0)
    daily_cap_eur: Decimal = Field(ge=0)
    per_job_cap_eur: Decimal = Field(ge=0)
    per_call_cap_eur: Decimal = Field(ge=0)
    estimate_safety_margin: Decimal = Field(ge=1)
    reservation_ttl_minutes: int = Field(ge=1)
    alert_at_fraction: Decimal = Field(gt=0, le=1)

    @model_validator(mode="after")
    def _caps_consistent(self) -> BudgetPolicy:
        if self.daily_cap_eur > self.monthly_cap_eur:
            raise ValueError("daily_cap_eur mag niet hoger zijn dan monthly_cap_eur")
        if self.per_job_cap_eur > self.daily_cap_eur:
            raise ValueError("per_job_cap_eur mag niet hoger zijn dan daily_cap_eur")
        if self.per_call_cap_eur > self.per_job_cap_eur:
            raise ValueError("per_call_cap_eur mag niet hoger zijn dan per_job_cap_eur")
        return self


class ProviderPolicy(_Frozen):
    enabled: bool
    paid: bool = True
    monthly_cap_eur: Decimal = Field(ge=0)
    allowed_models: tuple[str, ...] = ()
    # Voor providers die in credits rekenen (Higgsfield): wat kost 1 credit in euro?
    # Leeg = onbekend → de adapter weigert te schatten, dus geen enkele betaalde call.
    eur_per_credit: Decimal | None = Field(default=None, gt=0)


class PlatformPolicy(_Frozen):
    enabled: bool
    mode: Literal["api", "aggregator", "manual"]
    max_posts_per_day: int = Field(ge=0)


class ProductionPolicy(_Frozen):
    max_masters_per_day: int = Field(ge=0)
    require_human_approval: bool
    platforms: dict[str, PlatformPolicy]


class LengthRange(_Frozen):
    min: int = Field(gt=0)
    max: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> LengthRange:
        if self.min > self.max:
            raise ValueError("video_length_seconds.min > max")
        return self


class LearningPolicy(_Frozen):
    min_videos_per_variant: int = Field(ge=1)
    min_days_measured: int = Field(ge=1)
    auto_adjustable: tuple[str, ...]
    video_length_seconds: LengthRange


class Policy(_Frozen):
    version: int
    production_enabled: bool
    timezone: str
    fx: FxPolicy
    budget: BudgetPolicy
    providers: dict[str, ProviderPolicy]
    production: ProductionPolicy
    learning: LearningPolicy

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (KeyError, ValueError) as e:  # ZoneInfoNotFoundError is een KeyError
            raise ValueError(f"onbekende tijdzone: {v}") from e
        return v

    @model_validator(mode="after")
    def _provider_caps_within_budget(self) -> Policy:
        for name, p in self.providers.items():
            if p.monthly_cap_eur > self.budget.monthly_cap_eur:
                raise ValueError(f"provider {name}: monthly_cap_eur hoger dan totaal maandbudget")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def _floats_to_decimal(obj: Any) -> Any:
    """YAML levert floats; geld hoort Decimal te zijn (via str, dus exact)."""
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: _floats_to_decimal(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_floats_to_decimal(v) for v in obj]
    return obj


def parse_policy(text: str) -> Policy:
    return Policy.model_validate(_floats_to_decimal(yaml.safe_load(text)))


def load_policy(path: Path = POLICY_PATH) -> tuple[Policy, str]:
    """Geeft (policy, sha256-hash van het bestand). De hash gaat mee in de kostenadministratie."""
    raw = path.read_bytes()
    return parse_policy(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()[:16]
