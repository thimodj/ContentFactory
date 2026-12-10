"""Start de toolbox-API op de achtergrond (zonder venster), met log naar data/logs/toolbox-api.log.

Wordt bij het inloggen op Windows gestart via een snelkoppeling in de Opstartmap
(zie scripts/install_autostart.ps1). Handmatig:  .venv\\Scripts\\pythonw.exe scripts\\toolbox_service.py
Draait hij al (poort 8787 bezet), dan stopt deze tweede kopie meteen.
"""

from __future__ import annotations

import socket
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from factory import DATA_DIR  # noqa: E402

HOST, PORT = "127.0.0.1", 8787


def already_running() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex((HOST, PORT)) == 0


def main() -> int:
    log_dir = DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log = (log_dir / "toolbox-api.log").open("a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log  # pythonw heeft geen console
    print(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S} toolbox-service start ===")
    if already_running():
        print(f"poort {PORT} al in gebruik → toolbox draait al; deze kopie stopt.")
        return 0
    from factory.cli import main as cli_main

    return cli_main(["api", "--host", HOST, "--port", str(PORT)])


if __name__ == "__main__":
    raise SystemExit(main())
