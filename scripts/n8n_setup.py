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
import re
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


def _bind_workflows(obj, wf_ids: dict[str, str]):
    """"{{WF:<naam>}}" → id van die workflow in n8n (None als hij nog niet bestaat)."""
    if isinstance(obj, dict):
        return {k: _bind_workflows(v, wf_ids) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_bind_workflows(v, wf_ids) for v in obj]
    if isinstance(obj, str) and obj.startswith("{{WF:") and obj.endswith("}}"):
        return wf_ids.get(obj[5:-2])
    return obj


def _has_unbound(obj) -> bool:
    return "{{WF:" in json.dumps(obj, ensure_ascii=False)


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


def _publish_if_subworkflow(client: httpx.Client, wf: dict, wf_id: str) -> None:
    """Sub-workflows (aangeroepen door andere workflows) moeten gepubliceerd zijn."""
    if any(n["type"] == "n8n-nodes-base.executeWorkflowTrigger" for n in wf["nodes"]):
        r = client.post(f"/workflows/{wf_id}/activate")
        if r.status_code >= 300:
            raise SystemExit(f"workflow '{wf['name']}' publiceren mislukt: {r.status_code} {r.text[:300]}")


def ensure_workflows(client: httpx.Client, creds: dict[str, dict], update: bool) -> None:
    existing = {w["name"]: w["id"] for w in _all(client, "/workflows")}
    files = sorted((ROOT / "n8n" / "workflows").glob("*.json"))
    raw = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    # Workflows zonder verwijzingen eerst, zodat {{WF:..}}-doelen al bestaan.
    for wf_src in sorted(raw, key=_has_unbound):
        refs = re.findall(r"\{\{WF:(.+?)\}\}", json.dumps(wf_src, ensure_ascii=False))
        missing = [r for r in refs if r not in existing]
        if missing:
            raise SystemExit(f"workflow '{wf_src['name']}' verwijst naar onbekende workflow(s): {missing}")
        wf = _bind_workflows(_bind_credentials(wf_src, creds), existing)
        name = wf["name"]
        if name in existing:
            if not update:
                print(f"workflow '{name}': bestaat al (id {existing[name]}; --update om bij te werken)")
                continue
            r = client.put(f"/workflows/{existing[name]}", json=wf)
            if r.status_code >= 300:
                raise SystemExit(f"workflow '{name}' bijwerken mislukt: {r.status_code} {r.text[:300]}")
            print(f"workflow '{name}': bijgewerkt (id {existing[name]})")
            _publish_if_subworkflow(client, wf, existing[name])
            continue
        r = client.post("/workflows", json=wf)
        if r.status_code >= 300:
            raise SystemExit(f"workflow '{name}' aanmaken mislukt: {r.status_code} {r.text[:300]}")
        existing[name] = r.json()["id"]
        print(f"workflow '{name}': aangemaakt (id {existing[name]})")
        _publish_if_subworkflow(client, wf, existing[name])


def main() -> None:
    with httpx.Client(base_url=N8N, headers={"X-N8N-API-KEY": get_secret("n8n_api_key")}, timeout=20) as c:
        ensure_credentials(c)
        creds = {cr["name"]: cr for cr in _all(c, "/credentials")}
        ensure_workflows(c, creds, update="--update" in sys.argv)


if __name__ == "__main__":
    main()
