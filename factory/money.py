"""Geldbedragen als integer micro-euro's (1 EUR = 1_000_000) om floatfouten te vermijden."""

from decimal import ROUND_HALF_UP, Decimal

MICROS_PER_EUR = Decimal(1_000_000)


def to_micros(eur: Decimal | int | str) -> int:
    if isinstance(eur, float):
        raise TypeError("Gebruik Decimal of str voor geld, geen float.")
    return int((Decimal(eur) * MICROS_PER_EUR).to_integral_value(rounding=ROUND_HALF_UP))


def from_micros(micros: int) -> Decimal:
    return (Decimal(micros) / MICROS_PER_EUR).quantize(Decimal("0.000001"))


def fmt_eur(micros: int) -> str:
    return f"€{Decimal(micros) / MICROS_PER_EUR:,.2f}"
