from decimal import Decimal

import pytest
from pydantic import ValidationError

from factory.policy import load_policy, parse_policy

from .conftest import TEST_POLICY


def test_real_policy_is_valid_and_safe_by_default(real_policy_path):
    policy, h = load_policy(real_policy_path)
    assert len(h) == 16
    # Kill-switch is een eigenaar-keuze (sinds 2026-12-11 dagelijkse stand aan); altijd vereist:
    # menselijke goedkeuring vóór publicatie en de afgesproken plafonds.
    assert policy.production.require_human_approval is True
    assert policy.providers["higgsfield"].monthly_cap_eur == Decimal("108")  # = abonnement, geen extra credits
    assert policy.production.max_masters_per_day <= 4
    assert policy.budget.monthly_cap_eur == Decimal("130")  # eigenaar 2026-12-11 (Higgsfield €108 + tekst-AI)


def test_floats_become_exact_decimals():
    p = parse_policy(TEST_POLICY)
    assert p.fx.usd_to_eur == Decimal("0.9")
    assert isinstance(p.budget.daily_cap_eur, Decimal)


@pytest.mark.parametrize("old,new", [
    ("daily_cap_eur: 5", "daily_cap_eur: 50"),            # dag > maand
    ("per_job_cap_eur: 3", "per_job_cap_eur: 6"),         # job > dag
    ("per_call_cap_eur: 2", "per_call_cap_eur: 4"),       # call > job
    ("monthly_cap_eur: 8", "monthly_cap_eur: 80"),        # provider > totaal
    ("timezone: Europe/Amsterdam", "timezone: Mars/Olympus"),
    ("estimate_safety_margin: 1.0", "estimate_safety_margin: 0.5"),
    ("version: 1", "version: 1\nonbekend_veld: true"),    # extra velden verboden
])
def test_invalid_policies_rejected(old, new):
    with pytest.raises((ValidationError, ValueError)):
        parse_policy(TEST_POLICY.replace(old, new, 1))


def test_policy_is_immutable():
    p = parse_policy(TEST_POLICY)
    with pytest.raises(ValidationError):
        p.production_enabled = False  # type: ignore[misc]
