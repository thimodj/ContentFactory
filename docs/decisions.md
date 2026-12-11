# Beslissingenlog (ADR-light)

Elke beslissing: datum, besluit, waarom, wanneer herzien.

## 2026-12-09 — Architectuur goedgekeurd, start lokaal
- **Besluit:** bouwen volgens `plan-v1.md`, eerst alleen lokaal op de Windows-pc.
- **Waarom:** eigenaar-besluit; geen vaste hostingkosten in de MVP.
- **Herzien:** zodra 24/7 publiceren nodig is (fase 3 → VPS).

## 2026-12-09 — n8n is de orchestrator ("het bedrijf")
- **Besluit (eigenaar):** de agents draaien als workflows in n8n. De Python-factory wordt een lokale toolbox-API die n8n aanroept.
- **Budgetregels blijven:** dure generatie (Higgsfield/video) kan alleen via de toolbox-API met Budget Guard; n8n krijgt die sleutels niet. Claude-tekst via n8n-Anthropic-node, hard begrensd met een spend limit in de Anthropic Console.
- **Open:** n8n-installatie — Docker Desktop (toekomstvast) of npm met Node 24 (snel, maar n8n 3.0 stopt met npm).

## 2026-12-09 — Python 3.13 i.p.v. 3.15
- **Besluit:** projectomgeving op Python 3.13; 3.15-omgeving bewaard als `.venv315`.
- **Waarom:** `onnxruntime` (nodig voor faster-whisper en Kokoro) heeft nog geen wheel voor 3.15.

## 2026-12-09 — SQLite lokaal, PostgreSQL later
- **Besluit:** datalaag via SQLAlchemy Core; lokaal SQLite-bestand (`data/factory.db`), later PostgreSQL via `FACTORY_DATABASE_URL`.
- **Waarom:** Docker en PostgreSQL staan niet op de pc. Een databaseserver installeren voegt nu geen waarde toe. SQLAlchemy Core houdt de overstap klein. De Budget Guard gebruikt op SQLite `BEGIN IMMEDIATE` (schrijflock) en op PostgreSQL `SELECT … FOR UPDATE` op een lock-rij; concurrency is getest.
- **Herzien:** bij overstap naar VPS of als n8n/meerdere workers tegelijk schrijven.

## 2026-12-09 — Budgetplafonds standaard op €100-scenario
- **Besluit:** `config/policy.yaml` staat op het €100-scenario en `production_enabled: false`.
- **Waarom:** eigenaar heeft nog geen budgetscenario gekozen; veiligste standaard.
- **Herzien:** zodra de eigenaar €100/€200/€300 kiest. Alleen de eigenaar wijzigt policy.

## 2026-12-09 — Geld in micro-euro's (integers)
- **Besluit:** alle bedragen als integer micro-euro's (1 € = 1.000.000) in de database.
- **Waarom:** geen afrondingsfouten van floats bij optellen van kleine bedragen.

## 2026-12-09 — Verlopen reserveringen tellen mee
- **Besluit:** een reservering die niet binnen `reservation_ttl_minutes` is afgerekend wordt `expired` maar telt **mee** als uitgegeven tot handmatige reconciliatie.
- **Waarom:** als een proces crasht na een betaalde call weten we niet of er kosten waren. Conservatief = veilig.

## 2026-12-10 — Higgsfield: credits omrekenen naar euro via policy
- **Besluit:** Higgsfield rekent in credits. De Budget Guard blijft in euro's rekenen; de omrekening staat in `providers.higgsfield.eur_per_credit` (alleen eigenaar). Zonder die waarde genereert de adapter niets.
- **Waarom:** één budget over alle providers heen; abonnementscredits zijn ook geld (abonnementsprijs ÷ credits per maand).
- **Herzien:** bij wijziging van het Higgsfield-abonnement of de credittoekenning.

## 2026-12-10 — Higgsfield: mislukte jobs tellen mee tot reconciliatie
- **Besluit:** weigert de CLI vóór het aanmaken van een job (exitcode 4), dan wordt de reservering vrijgegeven. Is er mogelijk een job (mislukt, nsfw, time-out, onbekende fout), dan blijft de reservering staan tot handmatige reconciliatie met `higgsfield account transactions`.
- **Waarom:** het is niet bekend of Higgsfield credits terugstort bij een mislukte job. Conservatief = veilig.
- **Herzien:** na de kalibratierun / als het terugstortbeleid bekend is.

## 2026-12-10 — Higgsfield-modellen (keuze gedelegeerd aan Claude)
- **Besluit:** toegestaan zijn `kling4_0` (hoofdclips), `kling_4_0_flash` (standaard), `seedance_2_0_mini` (goedkope B-roll), `nano_banana_3` (beelden, 2k), `gpt_image_2_6` (beelden met tekst).
- **Waarom:** de nieuwste generaties binnen het per-call-plafond van €1 (incl. 20% marge ≈ 23 credits). Veo 3.1 (32 cr) en Seedance 2.5 (35 cr) passen niet. Gekozen op prijs en generatie, niet op een eigen kwaliteitsvergelijking.
- **Herzien:** na de eerste echte video's (kwaliteit per model naast elkaar leggen) of als het per-call-plafond verandert.

## 2026-12-10 — Higgsfield-parameters alleen volgens modelschema
- **Besluit:** de adapter accepteert alleen parameters die `hf model get <model>` noemt; CLI-opties (`workspace`, `json`, …) nooit. Mediaparameters (schema-type `object`/media-namen) alleen als pad binnen `data/` of als upload-id; gewone tekstparameters mogen geen bestandspad zijn. Waarden gaan als `--naam=waarde` naar de CLI; job-id's worden gecontroleerd vóór `wait`.
- **Waarom:** de CLI uploadt lokale paden automatisch naar Higgsfield. Zonder deze controle kan een (door een LLM aangestuurde) agent elk bestand van de pc laten uploaden. Gevonden door automatische security-review.
- **Herzien:** als de CLI een andere manier van media-uploads krijgt.

## 2026-12-10 — Markt en niche
- **Besluit (eigenaar):** video's in het Engels voor een internationaal publiek. Niche nog niet gekozen: de research-agent vergelijkt er 3 en adviseert; de eigenaar beslist (`config/strategy.yaml`).

## 2026-12-10 — Claude-aanroepen uit n8n ook via de Budget Guard
- **Besluit:** n8n reserveert vóór elke Claude-aanroep via de toolbox (`/llm/reserve`) en rekent daarna af op de echte `usage` (`/llm/settle`). Prijzen in `factory/llm_cost.py`.
- **Waarom:** de spend limit in de Anthropic Console is een vangnet achteraf; zo telt Claude mee in dag-, maand- en providerplafonds en werkt de kill-switch ook voor tekst.
- **Beperking:** de CEO-dagstart (≈1 cent) gebruikt dit nog niet; volgt. De toolbox vertrouwt de usage die n8n doorgeeft.
- **Herzien:** bij prijswijzigingen (bron: platform.claude.com/docs/en/about-claude/pricing).

## 2026-12-10 — Research alleen met echte bronnen
- **Besluit:** een idee wordt alleen een job als minstens één bron-URL letterlijk in de web-search-resultaten van díe run zat.
- **Waarom:** voorkomt verzonnen "trends" en verzonnen bronnen; basis voor claim-check later.
- **Uitvoering:** de toolbox haalt de zoekresultaat-URL's zelf uit het Claude-antwoord bij het afrekenen (`/llm/settle`) en koppelt ze aan die reservering; een rapport kan alleen die lijst gebruiken, één keer. Restrisico: n8n geeft het antwoord door; wie het agents-token heeft kan dat vervalsen. Volledig dicht = Claude-aanroep in de toolbox zelf doen (later te overwegen).

## 2026-12-10 — Niche
- **Besluit (eigenaar):** Space & night-sky facts, op advies van de research-run van 2026-12-10.

## 2026-12-10 — Scriptwriter: ideeën automatisch goedgekeurd, controles in de toolbox
- **Besluit:** ideeën binnen de strategie gaan zonder menselijke stap naar de scriptwriter (actor `ceo`); de eigenaar keurt de video vóór publicatie. Het script wordt in de toolbox gecontroleerd (lengte, hook, bronnen per bewering, beeldprompts, kosten); na 2 mislukte pogingen afgewezen.
- **Waarom:** één goedkeuringsmoment voor de eigenaar; een script kost cents, een fout script stoppen kost niets.

## 2026-12-10 — OpenAI-vergelijking (voorstel)
- **Voorstel:** OpenAI wordt aangeroepen door de toolbox zelf (niet door n8n), met de sleutel in Windows Credential Manager en een eigen providerplafond in policy.yaml. Zelfde idee → twee scripts (Claude/OpenAI), eigenaar kiest blind welke beter is.
- **Waarom:** n8n houdt dan geen extra betaalsleutel; de toolbox ziet de echte respons (geen vertrouwen op doorgegeven usage).
- **Nodig van eigenaar:** OpenAI API-sleutel met uitgavenlimiet; akkoord voor de policy-regel en het plafond.

## 2026-12-11 — Volledig geanimeerd met Seedance 2.5, 4 video's per dag
- **Besluit (eigenaar):** elke scène een Seedance 2.5-clip; 4 video's per dag, zelfde video op alle kanalen; werken tot de 3000 credits van het abonnement op zijn.
- **Uitvoering:** 720p (7 credits/s) en opschalen bij montage; clipduur = duur van de gesproken tekst (afgerond, 4–10 s), zodat er geen seconden te veel betaald worden; saldocheck per video vóór de eerste clip.
- **Gevolg:** ±14 video's per maand (±3–4 dagen bij 4/dag), daarna staat productie stil tot de credits vernieuwen. Stilstaand-beeld-stand (`mode: images`) blijft beschikbaar als goedkope terugval.
