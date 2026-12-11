"""Bedieningspaneel voor de eigenaar.

Gebruik:  .venv\\Scripts\\python -m factory <commando>
"""

from __future__ import annotations

import argparse
import getpass
import sys
from decimal import Decimal

from . import DATA_DIR, POLICY_PATH, STOP_FILE
from .budget import BudgetGuard
from .db import init_db, make_engine
from .jobs import HUMAN, State, create_job, list_jobs, transition
from .money import fmt_eur
from .policy import load_policy
from .vault import has_secret, set_secret


def _guard(engine):  # noqa: ANN001, ANN202
    return BudgetGuard(engine, lambda: load_policy(POLICY_PATH), stop_file=STOP_FILE)


def cmd_init_db(_a, engine) -> None:  # noqa: ANN001
    init_db(engine)
    print(f"Database klaar: {engine.url}")


def cmd_policy_check(_a, _engine) -> None:  # noqa: ANN001
    policy, h = load_policy(POLICY_PATH)
    print(f"Policy geldig (hash {h}). production_enabled={policy.production_enabled}")
    for name, p in policy.providers.items():
        print(f"  {name:12} enabled={p.enabled!s:5} paid={p.paid!s:5} cap={p.monthly_cap_eur} € "
              f"models={list(p.allowed_models)}")


def cmd_budget_status(_a, engine) -> None:  # noqa: ANN001
    s = _guard(engine).status()
    print(f"Policy {s['policy_hash']} | production_enabled={s['production_enabled']} | "
          f"noodstop={'AAN' if s['stop_file_active'] else 'uit'}")
    print(f"Maand: {fmt_eur(s['month_committed_micros'])} / {fmt_eur(s['month_cap_micros'])}")
    print(f"Vandaag: {fmt_eur(s['day_committed_micros'])} / {fmt_eur(s['day_cap_micros'])}")
    print(f"Open reserveringen: {s['open_reservations']} | verlopen (te reconciliëren): "
          f"{s['expired_unreconciled']}")
    for name, p in s["providers"].items():
        print(f"  {name:12} {fmt_eur(p['committed_micros'])} / {fmt_eur(p['cap_micros'])}"
              f"{'' if p['enabled'] else '  (uit)'}")


def cmd_budget_reconcile(a, engine) -> None:  # noqa: ANN001
    g = _guard(engine)
    if a.release:
        g.release(a.reservation_id, note=f"handmatig gereconcilieerd: {a.note or ''}")
    else:
        g.settle(a.reservation_id, Decimal(a.actual), note=f"handmatig gereconcilieerd: {a.note or ''}")
    print("Gereconcilieerd.")


def cmd_stop(_a, _engine) -> None:  # noqa: ANN001
    STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    STOP_FILE.write_text("Noodstop: alle betaalde aanroepen geblokkeerd.\n", encoding="utf-8")
    print(f"NOODSTOP AAN ({STOP_FILE}). Opheffen: python -m factory resume")


def cmd_resume(_a, _engine) -> None:  # noqa: ANN001
    if STOP_FILE.exists():
        STOP_FILE.unlink()
        print("Noodstop opgeheven.")
    else:
        print("Er was geen noodstop actief.")


def cmd_secret_set(a, _engine) -> None:  # noqa: ANN001
    value = getpass.getpass(f"Waarde voor {a.name} (wordt niet getoond; plakken met RECHTERMUISKLIK): ")
    value = value.strip()
    if any(ord(c) < 32 for c in value) or len(value) < 16:
        raise ValueError(f"invoer lijkt mislukt ({len(value)} tekens{', met stuurtekens' if value else ''}). "
                         "Plak met rechtermuisklik (Ctrl+V werkt hier vaak niet) en probeer opnieuw.")
    set_secret(a.name, value)
    print(f"Opgeslagen in Windows Credential Manager als content-factory/{a.name} ({len(value)} tekens).")


def cmd_secret_check(a, _engine) -> None:  # noqa: ANN001
    print(f"{a.name}: {'aanwezig' if has_secret(a.name) else 'ONTBREEKT'}")


def cmd_job_new(a, engine) -> None:  # noqa: ANN001
    jid = create_job(engine, a.title, kind=a.kind, niche=a.niche, actor=HUMAN)
    print(jid)


def cmd_job_list(a, engine) -> None:  # noqa: ANN001
    for j in list_jobs(engine, State(a.state) if a.state else None):
        print(f"{j['id']}  {j['state']:18} {j['kind']:5} {j['niche'] or '-':15} {j['title']}")


def cmd_job_approve(a, engine) -> None:  # noqa: ANN001
    transition(engine, a.job_id, State.SCHEDULED, actor=HUMAN, note=a.note)
    print("Goedgekeurd → SCHEDULED")


def cmd_review(_a, engine) -> None:  # noqa: ANN001
    import os

    from .review import UPLOAD_DIR, build_page, export_approved, pending

    def export_all() -> list:
        files = export_approved(engine, DATA_DIR)
        for f in files:
            print(f"  ✔ klaar om te uploaden: {f.name}")
        return files

    exported = bool(export_all())  # eerder goedgekeurd maar nog niet gekopieerd
    jobs = pending(engine)
    if not jobs:
        print("Geen nieuwe video's die op goedkeuring wachten.")
    for job in jobs:
        page = build_page(DATA_DIR, job)
        print(f"\n{job['title']}\n  overzicht: {page}")
        if hasattr(os, "startfile"):
            os.startfile(page)  # noqa: S606 — lokaal bestand dat we net zelf schreven
        while True:
            ans = input("  Goedkeuren? [j]a / [n]ee / [o]verslaan: ").strip().lower()
            if ans in {"j", "ja"}:
                transition(engine, job["id"], State.SCHEDULED, actor=HUMAN, note="goedgekeurd via review")
                print("  ✔ goedgekeurd")
                exported = bool(export_all()) or exported
                break
            if ans in {"n", "nee"}:
                note = input("  Reden (helpt de CEO leren): ").strip() or "afgewezen via review"
                transition(engine, job["id"], State.REJECTED, actor=HUMAN, note=note[:500])
                print("  ✘ afgewezen")
                break
            if ans in {"o", "overslaan"}:
                break
    print(f"\nUploadmap: {UPLOAD_DIR}")
    if exported and hasattr(os, "startfile"):
        os.startfile(UPLOAD_DIR)  # noqa: S606 — map met video's om te uploaden


def cmd_job_reject(a, engine) -> None:  # noqa: ANN001
    transition(engine, a.job_id, State.REJECTED, actor=HUMAN, note=a.note)
    print("Afgewezen → REJECTED")


DEMO_SCRIPT = (
    "Octopuses have three hearts, and two of them stop beating when they swim. "
    "That is why these brilliant animals prefer crawling over swimming. "
    "Their blood is blue, because it uses copper instead of iron to carry oxygen. "
    "And each of their eight arms can taste what it touches. "
    "So the next time you see an octopus, remember: you are looking at one of the strangest "
    "minds on our planet. Scientists think they may even dream, changing color while they sleep. "
    "Follow for more facts that sound fake but are true."
)


def cmd_demo_short(a, _engine) -> None:  # noqa: ANN001
    """Volledige gratis test: placeholder-beelden + Kokoro-stem + whisper + ondertitels + QA."""
    from . import DATA_DIR
    from .media.ff import run_ffmpeg
    from .media.pipeline import build_short

    work = DATA_DIR / "demo"
    work.mkdir(parents=True, exist_ok=True)
    sources = [
        "gradients=s=1080x1920:c0=0x0b1d3a:c1=0x1f6f8b:x0=0:y0=0:x1=1080:y1=1920",
        "mandelbrot=s=1080x1920",
        "gradients=s=1080x1920:c0=0x3a0b2e:c1=0xe07a5f:x0=1080:y0=0:x1=0:y1=1920",
        "cellauto=s=1080x1920:rule=110",
        "gradients=s=1080x1920:c0=0x14281d:c1=0x95d5b2:x0=0:y0=1920:x1=1080:y1=0",
    ]
    images = []
    for i, src in enumerate(sources):
        p = work / f"scene{i}.png"
        run_ffmpeg(["-f", "lavfi", "-i", src, "-frames:v", "1", str(p)])
        images.append(p)
    print("Placeholder-beelden klaar; stem + transcriptie + render (kan 1–3 min duren)...")
    res = build_short(a.script or DEMO_SCRIPT, images, work, voice=a.voice)
    print(res.qa.summary())
    print({k: (round(v, 2) if isinstance(v, float) else v) for k, v in res.qa.info.items()})
    print(f"Video: {res.video}")


def cmd_api(a, engine) -> None:  # noqa: ANN001
    import uvicorn

    from .api import create_app, load_tokens

    init_db(engine)
    app = create_app(engine, tokens=load_tokens())
    print(f"Toolbox-API op http://{a.host}:{a.port}  (docs: /docs)")
    uvicorn.run(app, host=a.host, port=a.port, log_level="info")


def cmd_api_token(a, _engine) -> None:  # noqa: ANN001
    import keyring

    from .api import TOKEN_AGENTS, TOKEN_APPROVAL, new_token
    from .vault import SERVICE

    names = {"agents": TOKEN_AGENTS, "approval": TOKEN_APPROVAL}
    if a.action == "init":
        for role, key in names.items():
            if keyring.get_password(SERVICE, key) and not a.rotate:
                print(f"{role}: bestaat al (gebruik --rotate om te vervangen)")
                continue
            keyring.set_password(SERVICE, key, new_token())
            print(f"{role}: aangemaakt")
        print("Bekijk ze (alleen in je eigen terminal) met: python -m factory api-token show")
    else:
        for role, key in names.items():
            print(f"{role:9} {keyring.get_password(SERVICE, key) or 'ONTBREEKT'}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="factory", description="AI Content Factory")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db", help="database aanmaken/bijwerken").set_defaults(fn=cmd_init_db)
    sub.add_parser("policy-check", help="policy.yaml valideren").set_defaults(fn=cmd_policy_check)
    sub.add_parser("budget", help="budgetstatus").set_defaults(fn=cmd_budget_status)

    r = sub.add_parser("reconcile", help="verlopen/open reservering handmatig afhandelen")
    r.add_argument("reservation_id")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--actual", help="werkelijke kosten in EUR")
    g.add_argument("--release", action="store_true", help="niets in rekening gebracht")
    r.add_argument("--note")
    r.set_defaults(fn=cmd_budget_reconcile)

    sub.add_parser("review", help="video's beoordelen die op jouw goedkeuring wachten").set_defaults(fn=cmd_review)
    sub.add_parser("stop", help="NOODSTOP: blokkeer alle betaalde calls").set_defaults(fn=cmd_stop)
    sub.add_parser("resume", help="noodstop opheffen").set_defaults(fn=cmd_resume)

    s = sub.add_parser("secret", help="secrets beheren")
    ssub = s.add_subparsers(dest="secret_cmd", required=True)
    s1 = ssub.add_parser("set")
    s1.add_argument("name")
    s1.set_defaults(fn=cmd_secret_set)
    s2 = ssub.add_parser("check")
    s2.add_argument("name")
    s2.set_defaults(fn=cmd_secret_check)

    api = sub.add_parser("api", help="start de toolbox-API voor n8n")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8787)
    api.set_defaults(fn=cmd_api)

    tk = sub.add_parser("api-token", help="API-tokens voor n8n beheren")
    tk.add_argument("action", choices=["init", "show"])
    tk.add_argument("--rotate", action="store_true")
    tk.set_defaults(fn=cmd_api_token)

    d = sub.add_parser("demo-short", help="gratis end-to-end testvideo (geen betaalde calls)")
    d.add_argument("--script", help="eigen Engelse tekst")
    d.add_argument("--voice", default="af_sarah")
    d.set_defaults(fn=cmd_demo_short)

    j = sub.add_parser("job", help="contentjobs")
    jsub = j.add_subparsers(dest="job_cmd", required=True)
    jn = jsub.add_parser("new")
    jn.add_argument("title")
    jn.add_argument("--kind", default="short", choices=["short", "long"])
    jn.add_argument("--niche")
    jn.set_defaults(fn=cmd_job_new)
    jl = jsub.add_parser("list")
    jl.add_argument("--state", choices=[s.value for s in State])
    jl.set_defaults(fn=cmd_job_list)
    for name, fn in (("approve", cmd_job_approve), ("reject", cmd_job_reject)):
        x = jsub.add_parser(name)
        x.add_argument("job_id")
        x.add_argument("--note")
        x.set_defaults(fn=fn)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    engine = make_engine()
    try:
        args.fn(args, engine)
    except Exception as e:  # nette foutmelding voor de eigenaar
        print(f"FOUT: {e}", file=sys.stderr)
        return 1
    return 0
