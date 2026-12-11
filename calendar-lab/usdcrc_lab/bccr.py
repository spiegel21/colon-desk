"""MONEX data for the lab from the BCCR SDDE REST API (the service that replaced the old SOAP one).

Docs: "Estándar electrónico para usar el nuevo SDDE" (BCCR, April 2025)
  https://gee.bccr.fi.cr/indicadoreseconomicos/Documentos/DocumentosMetodologiasNotasTecnicas/Estandar_API_SDDE.pdf

Where the sessions come from, in order:
1. The dashboard's `site/data/series.json` (written by ../fetch.py), when it is at least
   as recent as data/monex.csv. No API call at all, which is what the deploy uses.
2. One request for the whole MONEX table (cuadro 219, "Resumen de negociación en MONEX"),
   at most once an hour unless forced. BCCR throttles bursts with HTTP 429, so the client
   backs off for 10 s, 30 s, 60 s and 120 s (or the server's Retry-After) before giving up.

Token: BCCR Indicadores Económicos -> Mi Perfil -> Generar token. Set BCCR_TOKEN, or put it
in `calendar-lab/.bccr_token`, or a `BCCR_TOKEN=` line in the repo-root `.env` (all
git-ignored). It is sent as `Authorization: Bearer`.

Indicator codes in table 219: override with
BCCR_MONEX_CODES="vwap=3439,low=3436,high=3437,volume=3446,trades=3441" if BCCR renumbers
them. Every update cross-checks the new VWAP against the stored history and stops if they
disagree, so a wrong code cannot silently feed the lab bad prices.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

BASE = "https://apim.bccr.fi.cr/SDDE/api/Bccr.GE.SDDE.Publico.Indicadores.API"
ROOT = Path(__file__).resolve().parents[1]
MONEX_TABLE = 219
DASHBOARD_JSON = ROOT.parent / "site" / "data" / "series.json"
MIN_REFRESH = pd.Timedelta(hours=1)        # don't call the API again within an hour
RETRY_WAITS = (10, 30, 60, 120)            # seconds between retries on 429 / 5xx
DEFAULT_CODES = {"vwap": "3439", "low": "3436", "high": "3437", "volume": "3446", "trades": "3441"}
UA = "usdcrc-calendar-lab/1.0"
_sleep = time.sleep                        # patched in tests


class BCCRError(RuntimeError):
    pass


def token() -> str | None:
    """BCCR_TOKEN from the environment, else `.bccr_token`, else a `.env` line BCCR_TOKEN=...
    (in this folder or the repo root, where the dashboard's fetch.py keeps it)."""
    t = os.environ.get("BCCR_TOKEN", "").strip()
    if not t and (ROOT / ".bccr_token").exists():
        t = (ROOT / ".bccr_token").read_text().strip()
    for env in (ROOT / ".env", ROOT.parent / ".env"):
        if t or not env.exists():
            continue
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() == "BCCR_TOKEN":
                t = v.strip().strip('"').strip("'")
    return t or None


def codes() -> dict[str, str]:
    c = dict(DEFAULT_CODES)
    for part in filter(None, os.environ.get("BCCR_MONEX_CODES", "").split(",")):
        k, v = part.split("=")
        c[k.strip()] = v.strip()
    return c


def _get(path: str, params: dict, tok: str) -> dict:
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}",
                                               "Accept": "application/json", "User-Agent": UA})
    for i in range(len(RETRY_WAITS) + 1):
        last = i == len(RETRY_WAITS)
        wait = 0 if last else RETRY_WAITS[i]
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                body = json.loads(r.read().decode("utf-8"))
            if body.get("estado") is False:
                raise BCCRError(body.get("mensaje", "BCCR returned estado=false"))
            return body
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise BCCRError(f"BCCR refused the token (HTTP {e.code}). Generate a new one in "
                                "Mi Perfil -> Generar token and set BCCR_TOKEN.") from e
            if e.code == 429 and last:
                raise BCCRError("BCCR is rate-limiting this token (HTTP 429 Too Many Requests). Wait a "
                                "few minutes and run again; --offline works meanwhile.") from e
            if e.code not in (429, 500, 502, 503, 504) or last:
                raise BCCRError(f"BCCR API HTTP {e.code} for {path}") from e
            ra = e.headers.get("Retry-After") if e.headers else None
            if ra and ra.strip().isdigit():
                wait = max(wait, min(int(ra), 300))
            print(f"  BCCR answered HTTP {e.code}; retrying in {wait}s...", flush=True)
        except urllib.error.URLError as e:
            if last:
                raise BCCRError(f"Cannot reach the BCCR API: {e.reason}") from e
        _sleep(wait)
    raise BCCRError("unreachable")


def _sessions(df: pd.DataFrame) -> pd.DataFrame:
    """Daily series carry weekends and holidays forward; a session is a day with trades."""
    df = df[(df.trades.fillna(0) > 0) & df.vwap.notna()]
    df = df.rename(columns={"volume": "volume_usd"})
    df.index.name = "date"
    return df.reset_index()[["date", "vwap", "low", "high", "volume_usd"]]


def fetch_monex(start, end, tok: str) -> pd.DataFrame:
    """MONEX sessions between start and end, from ONE request for the whole table 219."""
    body = _get(f"/cuadro/{MONEX_TABLE}/series",
                {"fechaInicio": pd.Timestamp(start).strftime("%Y/%m/%d"),
                 "fechaFin": pd.Timestamp(end).strftime("%Y/%m/%d"), "idioma": "ES"}, tok)
    by_code = {}
    for blk in body.get("datos", []):
        for ind in blk.get("indicadores", [blk]):
            by_code[str(ind.get("codigoIndicador"))] = {
                pd.Timestamp(p["fecha"][:10]): p["valorDatoPorPeriodo"] for p in ind.get("series", [])}
    c = codes()
    missing = [code for code in c.values() if code not in by_code]
    if missing:
        raise BCCRError(f"MONEX table {MONEX_TABLE} has no indicator(s) {missing}: check BCCR_MONEX_CODES.")
    return _sessions(pd.DataFrame({k: pd.Series(by_code[code], dtype=float) for k, code in c.items()}))


def from_dashboard(path: Path = DASHBOARD_JSON) -> pd.DataFrame | None:
    """MONEX sessions from the dashboard's site/data/series.json, if it is there."""
    if not path.exists():
        return None
    m = json.loads(path.read_text(encoding="utf-8")).get("series", {}).get("monex")
    if not m or "cols" not in m:
        return None
    df = pd.DataFrame(m["d"], columns=m["cols"])
    df["date"] = pd.to_datetime(df["date"])
    return _sessions(df.set_index("date"))


def _merge(path: Path, old: pd.DataFrame, new: pd.DataFrame, label: str) -> str:
    if new.empty:
        raise BCCRError(f"{label} returned no MONEX sessions.")
    chk = old.merge(new, on="date", suffixes=("", "_new"))
    if len(chk):
        gap = (chk.vwap - chk.vwap_new).abs().max()
        if gap > 0.05:
            raise BCCRError(f"{label}: VWAP differs from the stored history by up to {gap:.2f} CRC on "
                            f"{len(chk)} overlapping sessions; check BCCR_MONEX_CODES.")
    out = (pd.concat([old[old.date < new.date.min()], new]).drop_duplicates("date", keep="last")
           .sort_values("date"))
    out.to_csv(path, index=False, date_format="%Y-%m-%d")
    return f"{label}: {len(out) - len(old)} new session(s), data through {out.date.max().date()}"


def update(path: Path = ROOT / "data" / "monex.csv", overlap_days: int = 45,
           dashboard: Path = DASHBOARD_JSON, force: bool = False) -> str:
    """Append new MONEX sessions to `path`. Returns a one-line status message."""
    old = pd.read_csv(path, parse_dates=["date"])
    since = old.date.max() - pd.Timedelta(days=overlap_days)
    dash = from_dashboard(dashboard)
    if dash is not None and len(dash) and dash.date.max() >= old.date.max():
        return _merge(path, old, dash[dash.date >= since], "Dashboard data (site/data/series.json)")
    stamp = path.with_name(".last_fetch")
    if not force and stamp.exists():
        age = pd.Timestamp.now() - pd.Timestamp(stamp.read_text().strip())
        if age < MIN_REFRESH:
            return (f"BCCR API skipped (called {int(age.total_seconds() // 60)} min ago, use --refresh to "
                    f"force); data through {old.date.max().date()}")
    tok = token()
    if not tok:
        raise BCCRError("No BCCR token: set BCCR_TOKEN, or add it to the repo-root .env (see README).")
    msg = _merge(path, old, fetch_monex(since, pd.Timestamp.today().normalize(), tok), "BCCR API")
    stamp.write_text(pd.Timestamp.now().isoformat(timespec="seconds"))
    return msg
