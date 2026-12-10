# AI Content Factory — plan v1 (deliverables A–G)

Opgesteld: 2026-12-09. Status: **architectuur goedgekeurd** (start lokaal).
Bronnen staan onderaan. Wat niet in een officiële bron bevestigd kon worden staat als **[te verifiëren]**.

## Kernconclusies

1. **Snapchat Spotlight is op korte termijn niet volledig te automatiseren.** Snap's Public Profile API is *allowlist-only*; toegang loopt via een Snap-contactpersoon. MVP: systeem maakt een kant-en-klaar "publish pack", mens uploadt (~2 min).
2. **Eigen publicatie-API's vereisen audits die weken duren.** TikTok: ongeaudit = alleen privé, max 5 gebruikers/24 u. YouTube: ongeverifieerd project = uploads privé. Meta: app review. MVP via aggregator (Upload-Post); eigen toegang parallel aanvragen.
3. **Volledig AI-gegenereerde video voor elke post past niet in €100–300.** 40 s Kling 3.0 ≈ $3,36 zonder mislukte pogingen. Haalbaar: hybride faceless (AI-stills + beweging + 1–2 korte AI-clips als hook) ≈ $0,70–1,10 per master.
4. **2–4 long-form YouTube-video's per dag afgeraden** — YouTube's "inauthentic content"-beleid (juli 2026 aangescherpt). Realistisch: 1–2 long-form per week + shorts.
5. **Eerste 3–6 maanden weinig tot geen inkomsten.** Monetisatiedrempels (Snapchat: 50k volgers + 25 posts/mnd); Shorts-RPM laag. Winst komt eerder uit long-form + affiliate → zwaar wegen in nichescore.

## A. Architectuur

Agents praten niet vrij met elkaar. Een deterministische orchestrator (state machine) stuurt elke contentjob; agents lezen/schrijven alleen via de database (blackboard). LLM-agents hebben geen sleutels van betaalde diensten: elke betaalde call gaat via één **Paid Call Gateway** met **Budget Guard**.

```
┌──────────────── CONTROL PLANE (mens + regels, niet door agents te wijzigen) ───────────────┐
│ config/policy.yaml (git, read-only voor agents) · kill-switch · Budget Guard + cost_ledger │
│ Approval-queue (CLI nu; later n8n-form / Telegram / e-mail)                                │
└──────────────▲──────────────────────────────────────▲─────────────────────────────────────┘
               │ reserve → execute → settle           │ goedkeuren / afwijzen
scheduler ──► ORCHESTRATOR "CEO" (Python state machine) ──► agent_log (alle acties)
                                │ leest/schrijft jobs
                                ▼
                    Database (SQLite lokaal → PostgreSQL later)
   Niche · Trend · Strategist · Scriptwriter · Creative Director · Analytics  ← LLM-rollen (Claude API)
                                │
                 ┌──────── PAID CALL GATEWAY (houdt alle sleutels) ────────┐
                 ▼                         ▼                               ▼
      Video Production             TTS (Kokoro lokaal,              Claude API
      (Higgsfield / fal.ai)         ElevenLabs optioneel)
                 ▼
      Video Editor-worker: FFmpeg + faster-whisper (+ later Remotion) → QA-gate
                 ▼
      Opslag: lokaal ./data (nu) → Cloudflare R2 (later; Instagram wil publieke URL)
                 ▼
      Distribution-adapters: YouTube · TikTok · Instagram [via Upload-Post] · Snapchat [handmatig pack]
                 ▼
      Analytics-collectors (24 u / 7 d / 28 d) → Analytics Agent → voorstellen binnen policy-grenzen
```

**Job-states:** `IDEA → IDEA_APPROVED → SCRIPTED → SCRIPT_QA → ASSETS → RENDERED → MEDIA_QA → AWAITING_APPROVAL → SCHEDULED → PUBLISHED → MEASURED`
Fouten: `FAILED_RETRYABLE` (max 3 pogingen), `BLOCKED_BUDGET`, `BLOCKED_POLICY`, `REJECTED`, `FAILED`.
Idempotency-key per publicatie → nooit dubbel posten.

**Budget Guard:** gateway → `reserve(provider, model, schatting, job_id)` → in één transactie met schrijflock check op kill-switch, model-allowlist, per-call-, per-video-, dag-, maand- en per-provider-plafond → call → `settle(actual)` of `release`. Verlopen reserveringen tellen conservatief mee als uitgegeven tot handmatige reconciliatie. Extra vangnet bij providers: Anthropic Console spend limit, prepaid credits, geen auto-top-up.

**Claude Code** = bouwen + wekelijkse CEO-review met de eigenaar. Productie roept de Claude API direct aan met strikte JSON-schema's.

## B. Agentmatrix

| Agent | Type | Verantwoordelijkheden | Model / tools | Mag geld uitgeven? |
|---|---|---|---|---|
| CEO / Orchestrator | Code + LLM-planner | Jobs, planning, statusbewaking, escalatie | Python state machine; Sonnet 5.5 weekplan | Nee — via gateway |
| Niche Research | LLM + data | Niches scoren: vraag, concurrentiegat, RPM/affiliate, productiekosten, claimrisico, evergreen | YouTube Data API (outliers), Google Trends (alpha), web search | Nee |
| Trend Research | Code + LLM | Dagelijkse trendsignalen, clustering | YouTube mostPopular, Trends, RSS; Haiku 5.5 | Nee |
| Content Strategist | LLM | Series, formats, platformverdeling, experimenten | Sonnet 5.5 | Nee |
| Scriptwriter | LLM | Hook, script, CTA, varianten; bron-URL per claim | Sonnet 5.5 + caching | Nee |
| Creative Director | LLM | Stijlgids, beeld/video-prompts, consistentie | Sonnet 5.5 | Nee |
| Video Production | Code | Beelden, clips, TTS | Higgsfield / fal.ai, Kokoro | Alleen via gateway |
| Video Editor | Code | Montage, ondertitels, loudness −14 LUFS, 9:16/16:9 | FFmpeg, faster-whisper, later Remotion | Nee |
| QA (sub-rol CEO) | Code + LLM | Techniek, claims/bronnen, licenties, policy | ffprobe, whisper vs script, Haiku 5.5 | Nee |
| Distribution | Code + LLM | Titels/hashtags, AI-labels, publiceren | Adapters + Upload-Post | Abonnement |
| Analytics | Code + LLM | Metrics, vergelijken, voorstellen | YouTube Analytics, IG Insights, TikTok stats | Nee |

**Zelflerend, met grenzen.** Automatisch binnen policy: hook/onderwerp-gewichten (Thompson sampling), lengte binnen bereik, posttijden, prompttemplates. Alleen voorstel (mens keurt goed): nieuwe niche/serie, volume omhoog, nieuw betaald model, budget- of policywijziging. Conclusies pas na ≥10 video's per variant en 7 dagen meten.

## C. Toolselectie (peildatum 2026-12-09)

| Tool | Agent | Licentie | Activiteit | Kosten | Oordeel |
|---|---|---|---|---|---|
| higgsfield-ai/skills + Higgsfield CLI | Video Production, Creative Director | MIT | ★2,2k, push 2026-12-06, v0.14.0 | Betaald plan of API/sec | ✅ Kiezen |
| fal.ai | Video Production (reserve) | – | – | per sec/beeld | ⏸ Reserve-adapter |
| FFmpeg | Video Editor | LGPL/GPL | – | €0 | ✅ Kern |
| SYSTRAN/faster-whisper | Editor, QA | MIT | ★27,4k | €0 | ✅ |
| hexgrad/kokoro (+ Kokoro-FastAPI) | TTS | Apache-2.0 (gewichten) [wrapper te verifiëren] | ★10,7k / ★5,8k | €0 | ✅ MVP-stem |
| ElevenLabs | TTS | – | – | Creator $22/mnd | ⏸ Fase 2 A/B |
| Remotion + remotion-dev/skills | Video Editor | Eigen licentie, gratis ≤3 personen | ★78,6k / ★9,1k | €0 | ⏸ Fase 2 |
| kajisho5/ffmpeg-skill | Dev-hulp | MIT | ★15,5k sinds sept 2026, 1 auteur | €0 | ⚠️ Optioneel, na code-review |
| n8n (self-host) | Planning/goedkeuring | Sustainable Use License | actief | €0 | ⏸ Later (geen Docker nu) |
| PostgreSQL | Alle | PostgreSQL | – | €0 | ⏸ Later; nu SQLite (zie decisions.md) |
| Cloudflare R2 | Opslag | – | – | 10 GB gratis, $0,015/GB, geen egress | ⏸ Bij publicatie |
| Upload-Post | Distribution MVP | – | – | ±$16–24/mnd | ✅ MVP (Snapchat niet ondersteund) |
| Postiz | Distribution | AGPL-3.0 | ★43,4k | €0 self-host | ❌ nu niet |
| Ayrshare | Distribution | – | – | ±$149/mnd | ❌ te duur |
| Claude API (Sonnet 5.5 / Haiku 5.5) | LLM-rollen | – | – | $2/$10 en $0,10/$0,50 per MTok | ✅ |
| Google APIs (YouTube Data/Analytics, Trends alpha) | Research/Analytics/Distribution | – | – | gratis quota | ✅ |
| Kleine trend-MCP's op GitHub | – | – | 0–68 sterren | – | ❌ |
| robonuggets/higgsfield-skill | – | – | onofficieel | – | ❌ overbodig |
| Ponytail (DietrichGebert/ponytail) | Alleen development | [te verifiëren] | – | €0 | ⚠️ geen video-tool |

**Higgsfield-risico:** een ingelogde CLI kan vanuit Claude Code credits uitgeven buiten de Budget Guard om. In productie roept alleen de gateway hem aan; in dev een permission-regel die `higgsfield generate` alleen met goedkeuring toestaat.

## D. Kostenplan (aanname $1 ≈ €0,90; kalibratierun ≤ €15 in week 1)

Per master (hybride, 35–45 s): Claude ±$0,05–0,10 · Kokoro $0 · 1 AI-clip 5 s ±$0,42 · 6–8 stills ±$0,20–0,50 [kalibreren] → **±$0,70–1,10**.

| €/mnd | €100 | €200 | €300 |
|---|---|---|---|
| Hosting | 0 (lokaal) | 10–15 (VPS) | 15 (VPS) |
| Self-hosted tools | 0 | 0 | 0 |
| R2 | 0–1 | 1–2 | 2 |
| Upload-Post | 15–22 | 15–22 | 22–30 |
| Claude API | 8–12 | 12–18 | 20–25 |
| ElevenLabs | – | 0–20 | 20 |
| Visuals/clips shorts | 25–35 (30 masters) | 50–70 (60) | 90–130 (90–120) |
| Long-form | – | ±20 (1/wk) | ±40 (2/wk) |
| Presentatortest | – | – | ±20 |
| Reserve | 15 | 20 | 25 |
| **Totaal** | **±65–85** | **±130–190** | **±250–300** |
| **Output per short-platform** | **1/dag** | **2/dag** | **3–4/dag** |

## E. MVP-roadmap

| Fase | Periode | Resultaat |
|---|---|---|
| 0. Aanvragen + onderzoek | Week 1 | YouTube-audit, Meta, TikTok, Snap-allowlist, Trends-alpha aanvragen; niche-top-5 met onderbouwing; kalibratierun ≤ €15 |
| 1. Eén video end-to-end | Week 2–3 | Budget Guard vóór eerste betaalde sleutel; script → TTS → visuals → FFmpeg → QA → goedkeuring → publicatie; 1/dag |
| 2. Meten | Week 4–6 | Analytics-collectors, dashboard, A/B 2 niches, 2/dag |
| 3. Leren | Week 7–10 | Thompson sampling; auto-approve bij hoge QA-score + steekproef; VPS; long-form |
| 4. Opschalen | Maand 3+ | Eigen adapters na audits; Snapchat-API bij allowlist; presentatoren; 3–4/dag als data het rechtvaardigt |

## F. Risicoanalyse

| Risico | Impact | Maatregel |
|---|---|---|
| Snapchat Public Profile API allowlist-only | Niet automatiseerbaar | Handmatig pack; allowlist parallel |
| TikTok-audit | Eigen adapter onbruikbaar | Upload-Post; later audit |
| YouTube ongeverifieerd = privé | Idem | Audit; quota ruim voldoende |
| Instagram: Business/Creator + publieke URL | Opzet | R2-URL; Upload-Post tijdens review |
| YouTube "inauthentic content" | Demonetisatie | Echte variatie, eigen waarde, beperkt long-form |
| AI-labels (TikTok `is_aigc` [te verifiëren], YouTube `status.containsSyntheticMedia`) | Policy | Altijd zetten in adapter; EU AI Act art. 50 [te verifiëren] |
| Feitelijke fouten | Strikes | Bron-URL per claim; QA; YMYL altijd menselijke review |
| Auteursrecht muziek/beeld; geen trending sounds via API | Claims | Alleen gelicenseerde assets, bewijs per asset |
| Te snel opschalen nieuwe accounts | Shadowban | Ramp-up, start 1/dag |
| Prijs/model-volatiliteit | Budget | Adapter-interface, per-model plafonds |
| Supply chain (skills/MCP's) | Veiligheid | Versies pinnen, review, sleutels alleen in gateway |
| Inkomsten blijven uit | Rendement | RPM/affiliate zwaar in nichescore |

Niet (direct) volledig automatiseerbaar: Snapchat-upload, platform-audits, eerste nichekeuze, YMYL-review, monetisatie-aanvragen.

## G. Installatieplan (volgorde)

0. Accounts + aanvragen (Google Cloud/YouTube + audit, Trends-alpha, Meta, TikTok, Snap Business + allowlist, Anthropic Console met spend limit, Upload-Post, Higgsfield na kalibratie, later R2).
1. Basis: Git ✅, Python ✅ (3.15), Node ✅ (26), FFmpeg ⏳.
2. Repo + `policy.yaml` + schema + **Budget Guard met tests vóór eerste betaalde sleutel** ✅ (zie README). Secrets via Windows Credential Manager (`keyring`).
3. Kokoro (TTS) + faster-whisper.
4. Higgsfield CLI + skills met permission-regel.
5. Planner/goedkeuring (n8n later; nu CLI).
6. Upload-Post-adapter + Snapchat-pack.
7. Later: Remotion, PostgreSQL, VPS, eigen adapters.

## Bronnen

- Snap Public Profile API: https://developers.snap.com/marketing-api/Public-Profile-API/GetStarted
- TikTok Direct Post: https://developers.tiktok.com/doc/content-posting-api-reference-direct-post
- TikTok Content Sharing Guidelines: https://developers.tiktok.com/doc/content-sharing-guidelines
- Instagram Content Publishing: https://developers.facebook.com/docs/instagram-platform/content-publishing/
- YouTube videos.insert: https://developers.google.com/youtube/v3/docs/videos/insert
- YouTube quota & audits: https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits
- YouTube revision history: https://developers.google.com/youtube/v3/revision_history
- Higgsfield integraties: https://higgsfield.ai/enterprise-help-center/platform/integrations
- Higgsfield API vs abonnement: https://higgsfield.ai/blog/ai-video-api-pricing-vs-subscriptions
- Higgsfield skills: https://github.com/higgsfield-ai/skills
- fal.ai pricing-overzicht: https://www.teamday.ai/blog/fal-ai-pricing-2026
- Upload-Post pricing/limits: https://www.upload-post.com/pricing/ · https://docs.upload-post.com/resources/pricing-and-limits
- Postiz: https://github.com/gitroomhq/postiz-app
- Remotion licentie: https://www.remotion.dev/docs/license
- n8n licentie: https://docs.n8n.io/n8n-community-license/sustainable-use-license
- Cloudflare R2: https://developers.cloudflare.com/r2/pricing/
- Hetzner prijsaanpassing: https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/
- Google Trends API alpha: https://developers.google.com/search/apis/trends
- Claude API pricing: https://platform.claude.com/docs/en/about-claude/pricing
- YouTube inauthentic content: https://www.tubefilter.com/2026/07/13/youtube-inauthentic-content-monetization-policy-update/
- YouTube disclosure: https://support.google.com/youtube/answer/14328491
- TikTok AI-content: https://support.tiktok.com/en/using-tiktok/creating-videos/ai-generated-content
- Snap monetisatie: https://newsroom.snap.com/snapchat-new-creator-monetization
