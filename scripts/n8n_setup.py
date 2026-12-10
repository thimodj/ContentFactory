"""n8n inrichten via de n8n-API (idempotent).

- Credential "Toolbox agents" (Header Auth, agents-token uit Windows Credential Manager),
  alleen bruikbaar richting host.docker.internal → het token kan nergens anders heen.
- Workflows uit n8n/workflows/*.json; bestaande (zelfde naam) worden overgeslagen,
  of bijgewerkt met --update. "{{CRED:<naam>}}" verwijst naar een credential in n8n op naam
  (ook credentials die de eigenaar zelf aanmaakte, zoals "Anthropic account").

Tokens en sleutels worden nooit geprint.
Gebruik:  .venv\\Scripts\\python scripts\\n8n_setup.py [--update]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from factory.api import load_tokens  # noqa: E402
from factory.vault import get_secret  # noqa: E402

N8N = "http://127.0.0.1:5678/api/v1"
TOOLBOX_HOST = "host.docker.internal"
CREDENTIALS = {
    "Toolbox agents": "agents",  # credentialnaam → tokenrol. Approval-token komt pas bij workflow 4.
}


def _all(client: httpx.Client, path: str) -> list[dict]:
    items, cursor = [], None
    while True:
        r = client.get(path, params={"limit": 100, **({"cursor": cursor} if cursor else {})})
        r.raise_for_status()
        body = r.json()
        items += body["data"]
        cursor = body.get("nextCursor")
        if not cursor:
            return items


def ensure_credentials(client: httpx.Client) -> dict[str, dict]:
    tokens = load_tokens()
    existing = {c["name"]: c for c in _all(client, "/credentials")}
    out = {}
    for name, role in CREDENTIALS.items():
        if name in existing:
            print(f"credential '{name}': bestaat al")
            out[name] = existing[name]
            continue
        if not tokens.get(role):
            raise SystemExit(f"token '{role}' ontbreekt: python -m factory api-token init")
        r = client.post("/credentials", json={
            "name": name, "type": "httpHeaderAuth",
            "data": {"name": "Authorization", "value": f"Bearer {tokens[role]}",
                     "allowedHttpRequestDomains": "domains", "allowedDomains": TOOLBOX_HOST},
        })
        if r.status_code >= 300:
            raise SystemExit(f"credential '{name}' aanmaken mislukt: {r.status_code} {r.text[:300]}")
        print(f"credential '{name}': aangemaakt (alleen naar {TOOLBOX_HOST})")
        out[name] = r.json()
    return out


def _bind_credentials(obj, creds: dict[str, dict]):
    if isinstance(obj, dict):
        return {k: _bind_credentials(v, creds) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_bind_credentials(v, creds) for v in obj]
    if isinstance(obj, str) and obj.startswith("{{CRED:") and obj.endswith("}}"):
        name = obj[7:-2]
        if name not in creds:
            raise SystemExit(f"credential '{name}' ontbreekt in n8n (maak hem aan in n8n → Credentials)")
        c = creds[name]
        return {"id": c["id"], "name": c["name"]}
    return obj


def ensure_workflows(client: httpx.Client, creds: dict[str, dict], update: bool) -> None:
    existing = {w["name"]: w for w in _all(client, "/workflows")}
    for f in sorted((ROOT / "n8n" / "workflows").glob("*.json")):
        wf = _bind_credentials(json.loads(f.read_text(encoding="utf-8")), creds)
        if wf["name"] in existing:
            wid = existing[wf["name"]]["id"]
            if not update:
                print(f"workflow '{wf['name']}': bestaat al (id {wid}; --update om bij te werken)")
                continue
            r = client.put(f"/workflows/{wid}", json=wf)
            if r.status_code >= 300:
                raise SystemExit(f"workflow '{wf['name']}' bijwerken mislukt: {r.status_code} {r.text[:300]}")
            print(f"workflow '{wf['name']}': bijgewerkt (id {wid})")
            continue
        r = client.post("/workflows", json=wf)
        if r.status_code >= 300:
            raise SystemExit(f"workflow '{wf['name']}' aanmaken mislukt: {r.status_code} {r.text[:300]}")
        print(f"workflow '{wf['name']}': aangemaakt (id {r.json()['id']})")


def main() -> None:
    with httpx.Client(base_url=N8N, headers={"X-N8N-API-KEY": get_secret("n8n_api_key")}, timeout=20) as c:
        ensure_credentials(c)
        creds = {cr["name"]: cr for cr in _all(c, "/credentials")}
        ensure_workflows(c, creds, update="--update" in sys.argv)


if __name__ == "__main__":
    main()
