"""Secrets via het OS-sleutelbeheer (Windows Credential Manager via `keyring`).

Geen .env-bestanden, geen omgevingsvariabelen, niets hardcoded.
Alleen de Paid Call Gateway en platform-adapters horen dit aan te roepen — nooit LLM-agents.
"""

from __future__ import annotations

import keyring

SERVICE = "content-factory"


class MissingSecret(Exception):
    pass


def get_secret(name: str) -> str:
    value = keyring.get_password(SERVICE, name)
    if not value:
        raise MissingSecret(
            f"Secret '{name}' ontbreekt. Zet het in je eigen terminal met:\n"
            f"  .venv\\Scripts\\python -m factory secret set {name}"
        )
    return value


def has_secret(name: str) -> bool:
    return bool(keyring.get_password(SERVICE, name))


def set_secret(name: str, value: str) -> None:
    if not value.strip():
        raise ValueError("lege waarde")
    keyring.set_password(SERVICE, name, value.strip())
