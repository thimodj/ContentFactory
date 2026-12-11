# Voortgangslogboek

Live bijgehouden tijdens het bouwen. Nieuwste bovenaan.

## 2026-12-10

### Na herstart
- ✅ Higgsfield-login door eigenaar (`higgsfield auth login`, OAuth). Werkruimte `a45c6d45-…` geselecteerd (enige, rol owner). CLI meldt plan **ultra**, **3010 credits**.
- ✅ Docker Desktop gestart door eigenaar (engine 29.10.1).
- ✅ n8n **3.5.5** draait via `n8n/docker-compose.yml` op http://localhost:5678 (alleen 127.0.0.1), `/healthz` ok. Image vastgepind op tag + digest `sha256:20463bad…`. Data in volume `n8n_data`; encryptiesleutel automatisch aangemaakt in dat volume.
- ⏳ Eigenaar maakt n8n-owneraccount aan (eerste bezoek aan localhost:5678).

### Higgsfield-adapter (`factory/providers/higgsfield.py`)
- ✅ Via officiële CLI: `generate cost` (gratis, exacte credits) → Budget Guard → `generate create` → `generate wait`.
- ✅ Credits → euro via nieuw policyveld `providers.higgsfield.eur_per_credit`; ontbreekt het, dan genereert de adapter niets.
- ✅ Afrekenen = exact geciteerde credits (niet de schatting met marge).
- ✅ Bij uitgeschakelde provider / kill-switch / niet-toegestaan model: zelfs geen kostenquote naar Higgsfield.
- ✅ Fout vóór job (exitcode 4) → reservering vrijgegeven; mislukte/onvoltooide job → reservering blijft staan (conservatief).
- ✅ 17 tests met nep-CLI (geen echte credits). Totaal 76 tests geslaagd.
- ℹ️ Live quotes (gratis): Kling 3.0 Turbo 5 s 9:16 = 7,5 cr · Seedance 2.0 Mini = 5 cr · Nano Banana 2 Lite = 1 cr.
- ⚠️ JSON-vorm van `create`/`wait` is afgeleid uit de CLI, nog niet live gezien → één kalibratierun nodig (±1 credit).
- ✅ Eigenaar: Ultra-plan €108/maand → `eur_per_credit: 0.036` in policy (Higgsfield blijft uit).
- ✅ Toolbox-API: `POST /generate/higgsfield/quote` (gratis) en `POST /generate/higgsfield` (betaald, via gateway; resultaat naar `data/jobs/<job>/higgsfield/`). Media alleen uit `data/` of als upload-id. 89 tests geslaagd.
- ✅ n8n-owneraccount aangemaakt door eigenaar.
- ✅ API-tokens aangemaakt (Windows Credential Manager). n8n-container bereikt de API via `http://host.docker.internal:8787` terwijl de API alleen op 127.0.0.1 luistert. Live quote via API: Kling 3.0 Turbo 5 s = 7,5 cr = €0,27.
- ✅ Eigenaar: akkoord kalibratierun, modelkeuze aan Claude. Toegestaan: `kling4_0` (18,75 cr), `kling_4_0_flash` (7,5), `seedance_2_0_mini` (5), `nano_banana_3` (0,5 bij 1k · 0,75 bij 2k), `gpt_image_2_6` (0,75).
- ✅ Kalibratierun 1 (nano_banana_3, 0,5 cr): job aangemaakt, maar `create --json` geeft een **lijst job-id's** (`["<uuid>"]`) → adapter las dat niet → reservering bleef (conservatief) staan. Opgelost; handmatig afgerekend op €0,018 na controle `account transactions` (exact 0,5 cr).
- ✅ Kalibratierun 2 via de toolbox-API: quote → Guard → create → wait → automatisch afgerekend (€0,018) → download naar `data/jobs/<job>/higgsfield/`. `wait --json` geeft `status`, `result_url` en `min_result_url` (preview, niet gedownload).
- ✅ Totaal kalibratie: 1 credit = €0,04. Saldo 3009 credits. Beeld 756×1344 bij 1k; voor 1080×1920 voortaan `resolution: 2k`.
- ✅ `production_enabled` weer op **false** na de kalibratie. 91 tests geslaagd.
- ✅ n8n-API-sleutel opgeslagen door eigenaar (2e poging; eerste keer plakte Ctrl+V 1 stuurteken → `secret set` weigert nu invoer < 16 tekens of met stuurtekens).
- ✅ `scripts/n8n_setup.py` (idempotent): credential **Toolbox agents** (Header Auth, agents-token, alleen bruikbaar naar `host.docker.internal`) + workflows uit `n8n/workflows/*.json`.
- ✅ Workflow `00 · Toolbox budgetcheck` aangemaakt en uitgevoerd (via `n8n execute` in de container): n8n leest de echte budgetstatus.
- ℹ️ Workflow handmatig testen vanuit de container: `docker exec -e N8N_RUNNERS_BROKER_PORT=5690 -e N8N_PORT=5691 -e QUEUE_HEALTH_CHECK_PORT=5692 content-factory-n8n-1 n8n execute --id <id>` (anders botst de task-broker-poort met de draaiende n8n).
- ✅ Toolbox-API als vaste dienst: snelkoppeling in de Opstartmap (`scripts/install_autostart.ps1`) start `scripts/toolbox_service.py` zonder venster bij elke login; log in `data/logs/toolbox-api.log`; dubbele start stopt vanzelf. Docker Desktop start al bij login; n8n herstart mee (`restart: unless-stopped`).
- ✅ Eerste git-commit (`ddcdc1b`); git-identiteit alleen voor dit project ingesteld.
- ✅ Eigenaar: Anthropic-credential in n8n ("Anthropic account"), spend limit in de Console.
- ✅ Security-review (3 rondes) op de Higgsfield-adapter verwerkt: parameters alleen volgens modelschema, media fail-closed alleen uit `data/`, CLI in lege werkmap, tekstwaarden genormaliseerd gecontroleerd.

### CEO-dagstart
- ✅ `factory/ceo.py` + `GET /ceo/status`, `POST/GET /ceo/dagplan`: deterministische grenzen (noodstop, kill-switch, onverrekende reserveringen, ≥3 wachtend op goedkeuring, budget per video, dagmaximum). Claude's voorstel wordt server-side begrensd en gelogd. 123 tests.
- ✅ Workflow `01 · CEO dagstart` (08:00 + handmatig): status → bij `go` Claude Sonnet 5.5 (adaptive, effort low) → JSON-dagplan → toolbox; anders "geen productie" + blokkades als escalaties, **zonder** Claude-call.
- ✅ Getest (productie dicht): route "geen productie" werkt, dagplan vastgelegd. Kalibratiejob afgesloten (REJECTED) zodat hij niet als video meetelt.
- ✅ Eigenaar-akkoord: Claude-route getest (kill-switch ±1 min open, daarna weer dicht). Sonnet 5.5 gaf een geldig JSON-dagplan (1 video, research: 3 niches vergelijken, escalatie: kies niche). Run-log: `data/logs/ceo-test-run.json`.
- ✅ Schema getest: trigger tijdelijk op 01:20 gezet → n8n startte de workflow zelf (execution 5, mode trigger, success, route "geen productie"). Daarna terug op **08:00 Europe/Amsterdam**; workflow staat **actief**.
- ℹ️ De CEO zag de afgesloten kalibratiejob als "afgewezen video". Onschuldig; afwijzingen krijgen later een reden mee zodat de CEO er echt van kan leren.
- ✅ Alles op GitHub: https://github.com/thimodj/ContentFactory (privé, branch `main`).

### Research-agent
- ✅ Eigenaar: video's in het **Engels, internationaal**; niche vrij laten onderzoeken → `config/strategy.yaml` (nieuw, eigenaar-bestand naast policy).
- ✅ Claude-aanroepen uit n8n lopen nu ook via de Budget Guard: `POST /llm/reserve` (bovengrens uit `factory/llm_cost.py`: tokens + web search $0,01/zoekopdracht) → Claude → `POST /llm/settle` (exact uit `usage`; HTTP-fout → vrijgeven; onbekend → blijft meetellen).
- ✅ `GET /research/context`, `POST /research/report`: rapport wordt gevalideerd (schema), ideeën alleen met een bron die echt in de zoekresultaten van die run zat, geen dubbele titels, max 5 per run; rapport in `data/research/`. Overslaan als ≥10 onbehandelde ideeën.
- ✅ Workflow `02 · Research` (Claude Sonnet 5.5 + web_search_20260318, max 5 zoekopdrachten); CEO start research automatisch als het dagplan ≥1 video bevat. Setup-script ondersteunt `{{WF:naam}}`.
- ✅ Gratis test met kill-switch dicht: gestopt bij "Budget reserveren" (KILL_SWITCH), Claude niet aangeroepen. 137 tests.
- ✅ Echte research-run (eigenaar-akkoord, kill-switch ±2 min open, daarna dicht): **€0,12** (33k in / 3k uit, Sonnet 5.5 + web search). 37 zoekresultaat-URL's, 3 niches vergeleken, advies: **Space & night-sky facts**; 5 ideeën als IDEA-jobs, alle met echte bronnen. Rapport: `data/research/research-20261210-013623.json`.
- ✅ Security-review: bronnencontrole leunde op een URL-lijst van n8n. Nu haalt de toolbox de URL's zelf uit het Claude-antwoord bij `/llm/settle` en bewaart ze bij de reservering; `/research/report` vereist een afgerekende research-reservering en is eenmalig per reservering. 139 tests. (Nieuwe route nog niet live met Claude gedraaid; volgende echte run bevestigt het.)
- ✅ Eigenaar koos niche **Space & night-sky facts** (`config/strategy.yaml`).

### Scriptwriter
- ✅ `factory/scriptwriter.py` + `POST /script/next` (oudste idee → IDEA_APPROVED, herkansingen eerst) en `POST /script/submit`.
- ✅ Controles: 4–10 scènes, voice-over 62–150 woorden (25–60 s × 2,5 woord/s), hook opent scène 1 (≤25 woorden), elke bewering heeft een bron uit het idee of een pagina die Claude in díe run echt ophaalde (door toolbox vastgelegd), geen tekst/URL's in beeldprompts, beeldkosten (nano_banana_3 2k) binnen jobplafond. Na 2 afgekeurde pogingen → REJECTED.
- ✅ Goedgekeurd script → `SCRIPT_QA` (klaar voor productie), opgeslagen in `data/jobs/<id>/script/`.
- ✅ Workflow `03 · Script` (Sonnet 5.5 + web_fetch, max 3 pagina's, geen extra kosten per ophaling); CEO → Research (wacht) → Script. Setup publiceert sub-workflows automatisch.
- ✅ Gratis test met kill-switch dicht: gestopt bij "Budget reserveren". 146 tests.
- ✅ Echte script-run (eigenaar-akkoord, kill-switch kort open, daarna dicht): **€0,054** (19k in / 2k uit). Eerste poging door alle controles: 7 scènes, 115 woorden (±46 s), 8 beweringen met bron (EarthSky, AccuWeather; beide echt opgehaald), beeldkosten ±€0,19. Job "Tonight's Shooting Stars…" staat in SCRIPT_QA.
- ℹ️ De toolbox controleert dat de bron gelezen is, niet dat de bewering letterlijk in de bron staat. Een goedkope fact-check (Haiku) kan dat later doen.
- ⏳ Claude ↔ OpenAI-vergelijking: wacht op OpenAI-sleutel + akkoord policy-regel (zie decisions).

## 2026-12-09

### Stap 3 — n8n-fundament (wacht op herstart)
- ✅ Eigenaar koos Docker Desktop. WSL2 3.0.5 + Docker Desktop 4.102.0 geïnstalleerd (log: `data/install-docker.log`). **Herstart nodig.**
- ✅ Toolbox-API (`factory/api.py`): jobs, budget, policy, render, bestanden; agents-token vs approval-token. 59 tests geslaagd.
- ✅ `n8n/docker-compose.yml` klaargezet (alleen localhost).
- ✅ Agent-organogram: `docs/n8n-agents.md`.
- ✅ Higgsfield CLI 1.2.2 (officieel, MIT) geïnstalleerd; `generate cost` geeft exacte credits vooraf → Budget Guard.
- ⏳ Na herstart: n8n starten, Higgsfield-login door eigenaar, Higgsfield-adapter, eerste n8n-workflows.

### Koerswijziging — n8n wordt het "bedrijf"
- Eigenaar wil een groep agents in **n8n** die het bedrijf runnen en video's maken.
- Nieuwe rolverdeling: n8n = CEO + agents + planning + goedkeuring; Python-factory = lokale **toolbox-API** (budget, render, QA, Higgsfield) die de n8n-agents aanroepen.
- Gevonden: n8n vereist Node 20.19–24.x (pc heeft 26) en vanaf n8n 3.0 alleen Docker. → keuze voorgelegd aan eigenaar.

### Stap 2 — Media-worker ✅
- ✅ Demo-short end-to-end: `data/demo/short.mp4` — 1080×1920, 30 fps, 29,6 s, −14,4 LUFS, script-match 98%, QA geslaagd. Rendertijd ±65 s.
- ✅ Opgelost: faster-whisper 1.2.1 werkt niet met PyAV 19 → audio wordt nu door FFmpeg gedecodeerd.
- ✅ Opgelost: stem te zacht (−16,5 LUFS) → compressie vóór normalisatie.
- ✅ Ondertitels blijven max 0,8 s staan in pauzes (geen flikkering).
- ✅ 53 tests geslaagd.
- ✅ Python 3.13 naast 3.15 (3.15 is te nieuw: `onnxruntime` heeft nog geen wheel). Oude omgeving bewaard als `.venv315`.
- ✅ FFmpeg geïnstalleerd via winget (`Gyan.FFmpeg`).
- ℹ️ Eigenaar heeft een **Higgsfield Max-plan**. Wordt na de media-worker als provider aangesloten (via de Budget Guard, met creditplafond).
- Gepland:
  1. Projectomgeving overzetten naar Python 3.13 (oude 3.15-omgeving blijft bewaard als `.venv315`).
  2. `factory/media/`: ffprobe-wrapper, renderer (beelden + stem → 9:16-video met beweging), karaoke-ondertitels, loudness −14 LUFS.
  3. Technische QA-check (resolutie, duur, audio, ondertitels).
  4. Tests met synthetisch gegenereerde testmedia (geen downloads nodig).
  5. Kokoro-stem (lokaal, gratis) + faster-whisper (woord-timestamps).

### Stap 1 — Fundament ✅
- Plan A–G opgeslagen (`docs/plan-v1.md`), beslissingen (`docs/decisions.md`).
- Policy, database, Budget Guard, Paid Call Gateway, job-state-machine, auditlog, secrets, CLI.
- 42 tests geslaagd (incl. 20 gelijktijdige reserveringen → precies 5 toegestaan).

### Productie + beoordeling
- ✅ `factory/production.py` + `POST /produce/next`: SCRIPT_QA → ASSETS → per scène één beeld (nano_banana_3, 9:16, 2k) via de Budget Guard → lokale voice-over/captions/render (scèneduur naar aantal woorden, motion uit het script) → media-QA → AWAITING_APPROVAL. Al gemaakte beelden worden bij hervatten niet opnieuw betaald. Eén productie tegelijk.
- ✅ Fouten: budget → BLOCKED_BUDGET; Higgsfield/download → FAILED_RETRYABLE; QA niet OK → één gratis herrender, daarna FAILED.
- ✅ `python -m factory review`: overzichtspagina per video (video, post-tekst, beweringen met bronnen, QA, scènes) in de browser; ja/nee in de terminal, reden bij afwijzen wordt vastgelegd.
- ✅ Workflow `04 · Productie`; CEO-keten: Research → Script → Productie. 152 tests.
- ✅ Eerste echte productie (eigenaar-akkoord). Beelden 1–6 direct; bij beeld 7 liep het wachten vast (pc in slaapstand) en werd de run afgebroken wegens geheugengebrek. Kill-switch daarna meteen dicht. Beeld 7 was wel klaar bij Higgsfield → gratis opgehaald, reservering gereconcilieerd op €0,027. Totaal 7 beelden = **€0,19**.
- ✅ Reparatie: CLI-time-out wordt een nette Higgsfield-fout; een aangemaakte maar niet opgehaalde job (`HiggsfieldPending`) wordt afgerekend op de exacte quote en het job-id per scène bewaard; hervatten haalt het resultaat gratis op (`collect`) i.p.v. opnieuw te betalen. Render-crash → FAILED_RETRYABLE.
- ✅ Media-QA ving een echte fout: Whisper kreeg het begin van het script als `initial_prompt` en sloeg daardoor de eerste ±14 s over (ondertitels ontbraken). Nu alleen een woordenlijst met namen; getallen tellen gelijk (13th = thirteenth). Match 74% → **98,7%**.
- ✅ Video "Tonight's Shooting Stars…" (40 s, 1080×1920, −14,4 LUFS) staat in **AWAITING_APPROVAL**. 158 tests.
- ⏳ Eigenaar: `python -m factory review` → goedkeuren; zelf uploaden vóór 13 december (publiceren is nog niet gebouwd).

### Volledig geanimeerd (Seedance 2.5) — 2026-12-11
- ✅ Eigenaar: video's volledig geanimeerd met **Seedance 2.5**, **4 per dag**, elke video naar alle kanalen; doorwerken tot de 3000 abonnementscredits op zijn (geen extra credits kopen).
- ✅ Quotes (gratis): Seedance 2.5 = 7 credits/s bij 720p (zonder eigen audio; 1080p 16/s, 480p 3/s). Saldo 3003,75 credits → ±14 video's van ±30 s.
- ✅ policy.yaml (eigenaar-akkoord): maand €130, dag €50, per video €14, per call €3,50, Higgsfield €108 (= abonnement), seedance_2_5 toegestaan, max 4 video's/dag, max 4 posts/dag per kanaal.
- ✅ strategy.yaml `production`: mode video, 720p, clips 4–10 s, doellengte 25–35 s, vaste stijlzin.
- ✅ Productie (video): eerst voice-over (gratis) → duur per scène uit woord-timestamps → saldocheck voor álle clips (anders niet beginnen) → per scène een clip van precies de benodigde lengte → montage (clips geschaald naar 1080×1920, eigen geluid weg, te korte clip houdt laatste frame vast) → QA. Stem klopt niet → stoppen vóór betaling. Hervatten hergebruikt stem en clips.
- ✅ Scriptwriter: lengte uit strategy, max 25 woorden per scène, kosten in credits geschat; prompt beschrijft bewegende shots.
- ✅ CEO: script + productie draaien per geplande video (max 4), na elkaar. 167 tests.
- ✅ Eerste geanimeerde testvideo "Why the Sun 'Stands Still' on December 21": script door Claude (6 scènes), 6 Seedance-clips, **210 credits (€7,56)**, 26,3 s, QA OK (98,8%), −14,6 LUFS. Kill-switch daarna dicht. Saldo 2793,75 credits.
- ✅ Onderweg: Higgsfield gaf een 503 tijdens het wachten op clip 3 → job-id bewaard, na hervatten gratis opgehaald (geen dubbele betaling). Ophaal-wachttijd voor video verhoogd naar 15 min (Seedance 2.5 doet ±3 min per clip). Stijlzin niet meer dubbel in de prompt.
- ✅ Eigenaar uploadt zelf: goedgekeurde video's + post-tekst (.txt) gaan naar `Video's\ContentFactory`. Automatisch publiceren vervalt voorlopig.
- ✅ Bureaublad-snelkoppelingen: ContentFactory (projectmap), ContentFactory – Uploaden, Video's beoordelen (start review).
- ✅ **Dagelijkse stand AAN** (eigenaar-akkoord 2026-12-11): kill-switch open, CEO 08:00 → research → 4× script → 4× productie, tot de credits op zijn.
- ⚠️ Docker Desktop start niet automatisch bij aanmelden → n8n draait dan niet om 08:00. Eigenaar: Docker Desktop → Settings → General → "Start Docker Desktop when you sign in".
- ⏳ Scripts via ChatGPT: wacht op OpenAI-API-sleutel.

### Status 2026-12-11 (einde dag)
- 🛑 **Noodstop AAN** op verzoek van de eigenaar ("laat uit tot ik zeg dat 't weer aan mag"). Kill-switch in policy staat nog op de dagelijkse stand; de noodstop blokkeert alle betaalde calls. Weer aan: `python -m factory resume` — alleen op verzoek van de eigenaar.
- Uploadmap: 2 video's (Geminiden — op verzoek eigenaar ondanks afwijzing door zwart speelvak; Zonnewende, geanimeerd).
- Higgsfield-saldo ±2790 credits. Uitgegeven deze maand €8,01.
