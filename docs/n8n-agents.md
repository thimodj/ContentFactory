# Het bedrijf in n8n — agents en workflows

**n8n** = het bedrijf: de CEO en de agents draaien als workflows met AI Agent-nodes (Claude).
**Toolbox-API** (`python -m factory api`, poort 8787) = gereedschap + veiligheidsregels.

```
            ┌─────────────────────────── n8n (localhost:5678) ───────────────────────────┐
 08:00 ───► │ 🏢 CEO dagstart ── budget ok? ──► 🔎 Research ─► ✍️ Script & Creative       │
            │                                   (Trend/Niche)   (Scriptwriter, QA,        │
            │                                                    Creative Director)       │
            │                                          ▼                                   │
            │               🎬 Productie ──► 📨 Jij keurt goed (formulier) ──► 📤 Distributie│
            │                                                                   ▼          │
            │                                    📊 Analytics ──► wekelijks strategie-advies│
            └───────────────┬───────────────────────────────┬──────────────────────────────┘
                            │ HTTP (agents-token)            │ HTTP (approval-token, alleen goedkeuren)
                            ▼                                ▼
               Toolbox-API: /jobs · /budget · /render/short · /generate/* (Higgsfield via Budget Guard)
```

## Workflows

| # | Workflow | Trigger | Agents (AI Agent-node) | Toolbox-API | Resultaat |
|---|---|---|---|---|---|
| 0 | 🏢 CEO dagstart | Schedule 08:00 | CEO (Claude Sonnet) | `GET /budget`, `GET /policy`, `GET /jobs` | Dagplan; start 1–3; stopt bij budget/noodstop |
| 1 | 🔎 Research | via CEO | Trend Research (Haiku), Niche Research (Sonnet, wekelijks) | `POST /jobs` (IDEA) | Ideeën met hook, invalshoek, bronnen |
| 2 | ✍️ Script & Creative | via CEO | Scriptwriter (Sonnet), Claim-checker (Haiku), Creative Director (Sonnet) | `POST /jobs/{id}/transition` | Script + bronnen + beeldprompts |
| 3 | 🎬 Productie | via CEO | — (deterministisch) | `POST /generate/image` *(volgt)*, `POST /render/short` | Video + QA-rapport → AWAITING_APPROVAL |
| 4 | ✅ Goedkeuring | n8n-formulier | — (**jij**) | `POST /jobs/{id}/approve` of `/reject` | SCHEDULED of REJECTED |
| 5 | 📤 Distributie | Schedule | Distribution (Haiku: titels/hashtags) | Upload-Post *(volgt)*; Snapchat-pakket | PUBLISHED |
| 6 | 📊 Analytics | dagelijks + wekelijks | Analytics + Strategist (Sonnet) | metrics *(volgt)* | Verbetervoorstellen (binnen policy) |

## Regels die n8n niet kan omzeilen

- Agents gebruiken het **agents-token**: ze kunnen jobs aanmaken/verplaatsen, maar **niet goedkeuren**.
- Alleen workflow 4 (jouw formulier) heeft het **approval-token**.
- Higgsfield/video-generatie alleen via de toolbox-API → Budget Guard (exacte credits via `higgsfield generate cost`).
- Claude-tekst: Anthropic-credential in n8n + **harde uitgavenlimiet in de Anthropic Console**.
- Noodstop: `python -m factory stop` blokkeert alle betaalde calls, ook als n8n doorloopt.
