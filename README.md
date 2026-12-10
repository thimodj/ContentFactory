# AI Content Factory

Grotendeels autonome contentfabriek (YouTube Shorts, TikTok, Instagram Reels, Snapchat Spotlight, YouTube)
met **harde budgetcontrole**. Volledig plan: [`docs/plan-v1.md`](docs/plan-v1.md) · Beslissingen: [`docs/decisions.md`](docs/decisions.md)

## Status

| Onderdeel | Status |
|---|---|
| Plan A–G | ✅ `docs/plan-v1.md` |
| Policy (`config/policy.yaml`), alleen eigenaar wijzigt | ✅ standaard €100-scenario, kill-switch **dicht** |
| Database (SQLite lokaal, PostgreSQL-klaar) | ✅ |
| Budget Guard (dag/maand/job/call/provider-plafonds, noodstop) | ✅ getest, incl. concurrency |
| Paid Call Gateway + Provider-interface | ✅ mock + Higgsfield |
| Job-state-machine met menselijke goedkeuring | ✅ |
| Auditlog van agentacties | ✅ |
| Secrets via Windows Credential Manager | ✅ |
| Media-worker (Kokoro-stem, faster-whisper, karaoke-ondertitels, FFmpeg, QA) | ✅ demo: `python -m factory demo-short` |
| Toolbox-API voor n8n (`python -m factory api`) | ✅ agents-token / approval-token |
| n8n via Docker (`n8n/docker-compose.yml`) | ✅ n8n 3.5.5 op http://localhost:5678 (vastgepind) |
| Higgsfield-adapter (via Budget Guard) | ✅ gekalibreerd (2 runs, €0,04); API `/generate/higgsfield` |
| n8n-agentworkflows (zie `docs/n8n-agents.md`) | 🟡 `00 · budgetcheck` ✅, `01 · CEO dagstart` ✅ (Claude-route nog te testen); overige agents ⏳ |
| Publicatie (Upload-Post) / analytics | ⏳ |

Live voortgang: [`docs/voortgang.md`](docs/voortgang.md)

## Snel starten

```powershell
cd C:\Users\thimo\Projects\ContentFactory
.\.venv\Scripts\python -m pytest -q            # alle tests
.\.venv\Scripts\python -m factory init-db       # database aanmaken
.\.venv\Scripts\python -m factory policy-check  # beleid valideren
.\.venv\Scripts\python -m factory budget        # budgetstatus
```

## Bediening

| Commando | Wat |
|---|---|
| `python -m factory stop` | **NOODSTOP** — blokkeert direct alle betaalde aanroepen |
| `python -m factory resume` | noodstop opheffen |
| `python -m factory budget` | uitgaven deze maand/dag per provider |
| `python -m factory reconcile <id> --actual 0.42` / `--release` | verlopen reservering handmatig afhandelen |
| `python -m factory secret set anthropic_api_key` | API-sleutel veilig opslaan (in je eigen terminal) |
| `python -m factory secret check anthropic_api_key` | controleren of sleutel aanwezig is |
| `python -m factory job new "titel" --niche x` | job aanmaken |
| `python -m factory job list [--state AWAITING_APPROVAL]` | jobs tonen |
| `python -m factory job approve <id>` / `reject <id>` | menselijke goedkeuring |

## Veiligheidsprincipes

1. **Geen betaalde call zonder Budget Guard.** Adapters worden alleen via `PaidCallGateway` aangeroepen; LLM-agents krijgen nooit sleutels.
2. **Beleid is read-only voor de code.** Alleen de eigenaar wijzigt `config/policy.yaml`. Elke kostenregel bewaart de policy-hash.
3. **Conservatief bij twijfel.** Onbekende kosten van een mislukte call blijven meetellen tot handmatige reconciliatie.
4. **Menselijke goedkeuring** vóór publicatie (`require_human_approval: true`); agents kunnen zichzelf niet goedkeuren.
5. **Secrets** alleen in Windows Credential Manager — nooit in bestanden of git.

## Structuur

```
config/policy.yaml     productiebeleid + budgetten (eigenaar)
factory/budget.py      Budget Guard
factory/gateway.py     Paid Call Gateway
factory/providers/     adapters per betaalde dienst
factory/jobs.py        state machine contentjobs
factory/agentlog.py    auditlog
factory/vault.py       secrets
factory/cli.py         bediening
tests/                 pytest
docs/                  plan + beslissingen
data/                  database, media (niet in git)
```
