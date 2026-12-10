"""AI Content Factory — kernpakket."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
POLICY_PATH = PROJECT_ROOT / "config" / "policy.yaml"
STOP_FILE = DATA_DIR / "STOP"
