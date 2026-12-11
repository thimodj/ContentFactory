"""Higgsfield-adapter via de officiële Higgsfield CLI (`higgsfield`, alias `hf`).

Alleen aanroepen via de PaidCallGateway (Budget Guard ervóór).

Kosten:
- `generate cost` geeft vóóraf het exacte aantal credits (gratis, maakt geen job).
- Credits → euro via `providers.higgsfield.eur_per_credit` in de policy. Ontbreekt die waarde,
  dan weigert de adapter te schatten → er gebeurt niets betaalds.
- Na succes wordt het vooraf geciteerde aantal credits afgerekend (niet de schatting mét marge).

Request-formaat:  {"params": {"prompt": "...", "duration": 5, "aspect_ratio": "9:16",
                              "start_image": "C:/pad/beeld.png"},
                   "wait_timeout": "20m"}
`model` = Higgsfield job_type (bijv. `kling3_0_turbo`).

Mislukkingen:
- CLI weigert vóór het aanmaken (onbekend model/parameter, exitcode 4) → zeker gratis → vrijgeven.
- Job aangemaakt maar mislukt/time-out/onbekend → kosten onbekend → reservering blijft staan
  en telt mee tot handmatige reconciliatie (`python -m factory reconcile`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import DATA_DIR
from ..policy import Policy
from .base import Provider, ProviderResult

# Exitcode van de CLI bij invoer-/validatiefouten (onbekend model, onbekende parameter,
# geen werkruimte). Dan is er aantoonbaar géén job aangemaakt.
EXIT_INVALID_INPUT = 4

DONE_OK = {"completed"}
DONE_BAD = {"failed", "nsfw", "canceled", "cancelled"}


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str], float], CliResult]


class HiggsfieldError(Exception):
    """Algemene fout; kosten onbekend."""


class HiggsfieldNotSubmitted(HiggsfieldError):
    """De CLI weigerde vóórdat er een job bestond → zeker niets gefactureerd."""


class HiggsfieldJobFailed(HiggsfieldError):
    def __init__(self, job_id: str, status: str, detail: str = ""):
        super().__init__(f"Higgsfield-job {job_id} eindigde als '{status}' {detail}".strip())
        self.job_id = job_id
        self.status = status


class HiggsfieldPending(HiggsfieldError):
    """Job is aangemaakt (dus betaald), maar het resultaat kwam niet binnen de wachttijd.
    Later gratis op te halen met `collect(job_id)`."""

    def __init__(self, job_id: str, detail: str, cost_eur: Decimal | None = None):
        super().__init__(f"Higgsfield-job {job_id} nog niet klaar: {detail}"[:500])
        self.job_id = job_id
        self.detail = detail
        self.cost_eur = cost_eur


def find_cli() -> str:
    exe = os.environ.get("FACTORY_HIGGSFIELD_BIN") or shutil.which("higgsfield") or shutil.which("hf")
    if not exe:
        raise HiggsfieldError("Higgsfield CLI niet gevonden (installeer @higgsfield/cli of zet FACTORY_HIGGSFIELD_BIN)")
    return exe


_EMPTY_CWD: str | None = None


def _empty_cwd() -> str:
    """Lege werkmap voor de CLI: een relatief pad kan zo nooit naar een echt bestand wijzen
    (de CLI uploadt lokale paden automatisch)."""
    global _EMPTY_CWD
    if _EMPTY_CWD is None or any(Path(_EMPTY_CWD).iterdir()):
        _EMPTY_CWD = tempfile.mkdtemp(prefix="hf-cwd-")
    return _EMPTY_CWD


def subprocess_runner(args: list[str], timeout_s: float) -> CliResult:
    try:
        p = subprocess.run([find_cli(), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout_s, check=False, cwd=_empty_cwd())
    except subprocess.TimeoutExpired as e:
        raise HiggsfieldError(f"Higgsfield-CLI gaf na {timeout_s:.0f}s geen antwoord") from e
    return CliResult(p.returncode, p.stdout, p.stderr)


PARAM_KEY = re.compile(r"^[a-z0-9_]{1,64}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
# Opties van de CLI zelf: nooit als modelparameter doorgeven, ook niet als een model zo'n naam zou hebben.
RESERVED_KEYS = {"json", "no_color", "help", "version", "wait", "wait_timeout", "wait_interval",
                 "timeout", "interval", "quiet", "workspace", "config", "output"}
# Mediaparameters: de CLI uploadt lokale paden hierin automatisch naar Higgsfield.
MEDIA_KEYS = {"image", "video", "audio", "start_image", "end_image", "medias",
              "image_references", "video_references", "audio_references"}
_MEDIA_SUFFIXES = ("_image", "_images", "_video", "_videos", "_audio", "_references", "_media", "_medias")
_URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(//|[\\/])|^file:", re.IGNORECASE)
SCALAR_TYPES = {"string", "integer", "number", "boolean", "string|null", "integer|null",
                "number|null", "boolean|null"}
_PATHLIKE = re.compile(r"^([A-Za-z]:|[\\/]|~|\.\.?[\\/])|[\\/]\.\.([\\/]|$)")


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def check_text_value(key: str, v: str) -> None:
    """Tekst mag nooit als pad of URI gelezen kunnen worden. Gecontroleerd op de gestripte waarde."""
    s = v.strip()
    if key == "prompt":
        # Vrije tekst (mag '/' en regeleinden bevatten), maar niet beginnen als pad/URI.
        if _CONTROL.search(v):
            raise HiggsfieldNotSubmitted("prompt bevat stuurtekens")
        if _PATHLIKE.match(s) or _URI.match(s):
            raise HiggsfieldNotSubmitted("prompt mag niet beginnen met een bestandspad of URI")
        return
    if v != s or "\n" in v or "\t" in v or _CONTROL.search(v):
        raise HiggsfieldNotSubmitted(f"{key}: spaties rondom of stuurtekens niet toegestaan")
    # (geen pathlib .drive: op Windows ziet die '9:16' als station '9:')
    if _PATHLIKE.search(s) or _URI.search(s):
        raise HiggsfieldNotSubmitted(f"{key}: bestandspad of URI niet toegestaan")


def is_media_param(name: str, type_: str) -> bool:
    """Fail closed: alles wat geen gewoon scalair type is (array, object, onbekend) telt als media."""
    t = type_.strip().lower()
    if t not in SCALAR_TYPES:
        return True
    if not t.startswith("string"):
        return False  # getal of ja/nee kan geen bestand zijn (bijv. seedance generate_audio)
    return name in MEDIA_KEYS or name.endswith(_MEDIA_SUFFIXES)


def params_to_args(params: dict[str, Any]) -> list[str]:
    """`--naam=waarde`: een waarde kan zo nooit als losse CLI-optie gelezen worden."""
    args: list[str] = []
    for key, value in params.items():
        if not PARAM_KEY.match(key) or key in RESERVED_KEYS:
            raise HiggsfieldNotSubmitted(f"ongeldige parameternaam: {key!r}")
        if value is None:
            continue
        for v in value if isinstance(value, list) else [value]:  # lijst → vlag herhalen
            if isinstance(v, bool):
                v = "true" if v else "false"
            args.append(f"--{key}={v}")
    return args


def _parse_duration_s(text: str) -> float:
    """'20m' / '90s' / '1h' → seconden (alleen voor de subprocess-time-out)."""
    units = {"s": 1, "m": 60, "h": 3600}
    text = text.strip()
    if text and text[-1] in units:
        return float(text[:-1]) * units[text[-1]]
    return float(text)


def _extract_urls(job: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for key in ("result_url", "url", "video_url"):  # min_result_url = preview, niet downloaden
        v = job.get(key)
        if isinstance(v, str) and v.startswith("http"):
            urls.append(v)
    for key in ("urls", "image_urls", "results"):
        v = job.get(key)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str) and item.startswith("http"):
                    urls.append(item)
                elif isinstance(item, dict):
                    urls += _extract_urls(item)
    for key in ("result", "results"):
        v = job.get(key)
        if isinstance(v, dict):
            urls += _extract_urls(v)
    return list(dict.fromkeys(urls))


def _first_job(data: Any) -> dict[str, Any]:
    """`create --json` kan één job of een lijst jobs teruggeven."""
    if isinstance(data, list):
        if not data:
            raise HiggsfieldError("lege respons van Higgsfield")
        data = data[0]
    if isinstance(data, dict) and isinstance(data.get("jobs"), list) and data["jobs"]:
        data = data["jobs"][0]
    if not isinstance(data, dict):
        raise HiggsfieldError(f"onverwachte respons: {str(data)[:200]}")
    return data


MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024


def download(url: str, dest_dir: Path, name: str, opener: Callable = urllib.request.urlopen) -> Path:
    """Resultaat van Higgsfield binnenhalen (alleen https, met groottelimiet)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise HiggsfieldError(f"alleen https-downloads toegestaan: {url[:100]}")
    suffix = Path(parsed.path).suffix.lower()
    if not suffix or len(suffix) > 6 or not suffix[1:].isalnum():
        suffix = ".bin"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{name}{suffix}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    total = 0
    with opener(url, timeout=120) as resp, tmp.open("wb") as f:
        while chunk := resp.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                f.close()
                tmp.unlink(missing_ok=True)
                raise HiggsfieldError("download groter dan 500 MB; afgebroken")
            f.write(chunk)
    tmp.replace(dest)
    return dest


def _created_job_id(data: Any) -> str:
    """`create --json` geeft een lijst job-id's (live gezien: ["<uuid>"]); ook objecten accepteren."""
    if isinstance(data, list) and data and isinstance(data[0], str):
        return data[0]
    try:
        job = _first_job(data)
    except HiggsfieldError as e:
        raise HiggsfieldError(f"job aangemaakt maar id onleesbaar: {str(data)[:300]}") from e
    job_id = str(job.get("id") or job.get("job_id") or "")
    if not job_id:
        raise HiggsfieldError(f"job aangemaakt maar zonder id: {job!r}"[:500])
    return job_id


class HiggsfieldProvider(Provider):
    name = "higgsfield"

    def __init__(self, runner: Runner = subprocess_runner, cli_timeout_s: float = 120,
                 media_root: Path = DATA_DIR):
        self._run = runner
        self._cli_timeout_s = cli_timeout_s
        self._media_root = Path(media_root).resolve()
        self._schemas: dict[str, dict[str, str]] = {}
        # (model, params-json) → (credits, euro per credit) uit de laatste quote: afrekenen is exact.
        self._quoted: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}

    # ── helpers ──────────────────────────────────────────────────────────────
    @staticmethod
    def _key(model: str, params: dict[str, Any]) -> tuple[str, str]:
        return model, json.dumps(params, sort_keys=True, default=str)

    def _json(self, args: list[str], timeout_s: float | None = None) -> Any:
        r = self._run([*args, "--json", "--no-color"], timeout_s or self._cli_timeout_s)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout).strip()[:500]
            if r.returncode == EXIT_INVALID_INPUT:
                raise HiggsfieldNotSubmitted(f"Higgsfield weigerde invoer: {msg}")
            raise HiggsfieldError(f"Higgsfield CLI exitcode {r.returncode}: {msg}")
        try:
            return json.loads(r.stdout)
        except json.JSONDecodeError as e:
            raise HiggsfieldError(f"geen geldige JSON van Higgsfield: {r.stdout[:200]!r}") from e

    def schema(self, model: str) -> dict[str, str]:
        """Parameternaam → type, uit `model get` (gratis, gecachet per proces)."""
        if not PARAM_KEY.match(model):
            raise HiggsfieldNotSubmitted(f"ongeldige modelnaam: {model!r}")
        if model not in self._schemas:
            data = self._json(["model", "get", model])
            params = data.get("params") if isinstance(data, dict) else None
            if not isinstance(params, list):
                raise HiggsfieldError(f"geen parameterschema voor {model}")
            self._schemas[model] = {str(p["name"]): str(p.get("type", "")) for p in params
                                    if isinstance(p, dict) and "name" in p}
        return self._schemas[model]

    def _media_value(self, key: str, v: Any) -> str:
        if not isinstance(v, str):
            raise HiggsfieldNotSubmitted(f"{key}: verwacht pad binnen data/ of upload-id")
        if UUID_RE.match(v):
            return v
        path = Path(v)
        path = (self._media_root / path).resolve() if not path.is_absolute() else path.resolve()
        if not path.is_relative_to(self._media_root):
            raise HiggsfieldNotSubmitted(f"{key}: pad buiten data/: {v}")
        if not path.is_file():
            raise HiggsfieldNotSubmitted(f"{key}: bestand niet gevonden: {v}")
        return str(path)

    def prepare_params(self, model: str, params: dict[str, Any]) -> dict[str, Any]:
        """Alleen parameters uit het modelschema. Media uitsluitend uit data/ (of upload-id):
        de CLI uploadt lokale paden automatisch, dus anders kan elk bestand van de pc weglekken."""
        schema = self.schema(model)
        out: dict[str, Any] = {}
        for key, value in params.items():
            if not PARAM_KEY.match(key) or key in RESERVED_KEYS:
                raise HiggsfieldNotSubmitted(f"ongeldige parameternaam: {key!r}")
            if key not in schema:
                raise HiggsfieldNotSubmitted(f"{model} kent parameter '{key}' niet")
            if value is None:
                continue
            values = value if isinstance(value, list) else [value]
            if is_media_param(key, schema[key]):
                resolved = [self._media_value(key, v) for v in values]
            else:
                for v in values:
                    if not isinstance(v, (str, int, float, bool)):
                        raise HiggsfieldNotSubmitted(f"{key}: alleen tekst, getal of ja/nee")
                    if isinstance(v, str):
                        check_text_value(key, v)
                resolved = values
            out[key] = resolved if isinstance(value, list) else resolved[0]
        return out

    def quote_credits(self, model: str, params: dict[str, Any]) -> Decimal:
        """Exacte prijs in credits (gratis; maakt geen job aan)."""
        prepared = self.prepare_params(model, params)
        data = self._json(["generate", "cost", model, *params_to_args(prepared)])
        try:
            credits = Decimal(str(data["credits"]))
        except (KeyError, TypeError, ArithmeticError) as e:
            raise HiggsfieldError(f"kostenrespons zonder credits: {data!r}") from e
        if credits < 0:
            raise HiggsfieldError(f"negatieve kosten: {credits}")
        return credits

    # ── Provider-interface ───────────────────────────────────────────────────
    def estimate_cost_eur(self, model: str, request: dict[str, Any], policy: Policy) -> Decimal:
        prov = policy.providers.get(self.name)
        if (prov is None or not prov.enabled or not policy.production_enabled
                or model not in prov.allowed_models):
            # De Budget Guard weigert dit hoe dan ook (met de juiste reden in het log);
            # dan ook niets naar Higgsfield sturen, zelfs geen gratis kostenquote/upload.
            return Decimal("0")
        if prov.eur_per_credit is None:
            raise HiggsfieldError("providers.higgsfield.eur_per_credit ontbreekt in de policy; "
                                  "zonder prijs per credit wordt niets gegenereerd")
        params = request.get("params", {})
        credits = self.quote_credits(model, params)
        self._quoted[self._key(model, params)] = (credits, prov.eur_per_credit)
        return credits * prov.eur_per_credit

    def execute(self, model: str, request: dict[str, Any]) -> ProviderResult:
        params = request.get("params", {})
        quote = self._quoted.pop(self._key(model, params), None)
        if quote is None:
            # Zonder voorafgaande quote nooit uitvoeren (de gateway schat altijd eerst).
            raise HiggsfieldNotSubmitted("geen kostenquote voor deze aanvraag; niet uitgevoerd")
        credits, eur_per_credit = quote

        prepared = self.prepare_params(model, params)
        job_id = _created_job_id(self._json(["generate", "create", model, *params_to_args(prepared)]))
        if not JOB_ID_RE.match(job_id):
            raise HiggsfieldError(f"job aangemaakt maar onverwacht id-formaat: {job_id[:80]!r}")

        wait = str(request.get("wait_timeout", "20m"))
        if not re.fullmatch(r"\d{1,3}[smh]", wait):
            wait = "20m"
        cost = credits * eur_per_credit
        try:
            job = self._finished(job_id, wait)
        except HiggsfieldPending as e:
            raise HiggsfieldPending(job_id, e.detail, cost) from e
        status = str(job.get("status", "")).lower()

        return ProviderResult(
            output={"job_id": job_id, "status": status, "urls": _extract_urls(job), "raw": job},
            actual_cost_eur=cost,
            meta={"credits": str(credits)},
        )

    def _finished(self, job_id: str, wait: str) -> dict:
        """Wacht op een bestaande job. Klaar → job-dict; mislukt → HiggsfieldJobFailed; anders HiggsfieldPending."""
        try:
            job = _first_job(self._json(["generate", "wait", job_id, f"--timeout={wait}", "--quiet"],
                                        timeout_s=_parse_duration_s(wait) + 60))
        except HiggsfieldNotSubmitted:
            raise
        except HiggsfieldError as e:
            raise HiggsfieldPending(job_id, str(e)) from e
        status = str(job.get("status", "")).lower()
        if status in DONE_BAD:
            raise HiggsfieldJobFailed(job_id, status, str(job.get("fail_reason") or job.get("error") or ""))
        if status not in DONE_OK:
            raise HiggsfieldPending(job_id, f"status '{status or 'onbekend'}'")
        return job

    def balance(self) -> Decimal:
        """Gratis: huidig creditsaldo van het account (`account status`)."""
        data = self._json(["account", "status"])
        try:
            credits = Decimal(str(data["credits"]))
        except (KeyError, TypeError, ArithmeticError) as e:
            raise HiggsfieldError(f"onverwacht antwoord van account status: {str(data)[:200]}") from e
        if credits < 0:
            raise HiggsfieldError(f"negatief saldo gemeld: {credits}")
        return credits

    def collect(self, job_id: str, wait: str = "2m") -> list[str]:
        """Gratis: resultaat-URL's van een eerder aangemaakte job ophalen."""
        if not JOB_ID_RE.match(job_id) or not re.fullmatch(r"\d{1,3}[smh]", wait):
            raise HiggsfieldNotSubmitted("ongeldig job-id of wachttijd")
        return _extract_urls(self._finished(job_id, wait))

    def charged_on_failure(self, model: str, request: dict[str, Any], error: Exception) -> Decimal | None:
        if isinstance(error, HiggsfieldNotSubmitted):
            return Decimal("0")
        if isinstance(error, HiggsfieldPending) and error.cost_eur is not None:
            return error.cost_eur  # aangemaakt = betaald; resultaat komt later via collect()
        return None  # job bestond mogelijk → conservatief: telt mee tot reconciliatie
