"""Client for the BCCR SDDE REST API (the service that replaced the old SOAP one).

Docs: "Estándar electrónico para usar el nuevo SDDE" (BCCR, April 2025)
  https://gee.bccr.fi.cr/indicadoreseconomicos/Documentos/DocumentosMetodologiasNotasTecnicas/Estandar_API_SDDE.pdf

Token: register at the BCCR Indicadores Económicos site, then Mi Perfil -> Generar
token. Pass it as the BCCR_TOKEN environment variable or put it in a file named
`.bccr_token` in calendar-lab/, or a BCCR_TOKEN= line in the repo-root `.env` (all git-ignored). It is sent as `Authorization: Bearer`.

MONEX daily data comes from table (cuadro) 219, "Resumen de negociación en MONEX".
The indicator codes below are the ones the series carry; if BCCR renumbers them,
override with BCCR_MONEX_CODES="vwap=3439,low=3436,high=3437,volume=3446,trades=3441".
`update()` cross-checks the downloaded VWAP against the bundled history and stops
if they disagree, so a wrong code cannot silently feed the lab bad prices.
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
DEFAULT_CODES = {"vwap": "3439", "low": "3436", "high": "3437", "volume": "3446", "trades": "3441"}
UA = "usdcrc-calendar-lab/1.0"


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


def _get(path: str, params: dict, tok: str, tries: int = 4) -> dict:
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}",
                                               "Accept": "application/json", "User-Agent": UA})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = json.loads(r.read().decode("utf-8"))
            if body.get("estado") is False:
                raise BCCRError(body.get("mensaje", "BCCR returned estado=false"))
            return body
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise BCCRError(f"BCCR refused the token (HTTP {e.code}). Generate a new one in "
                                "Mi Perfil -> Generar token and set BCCR_TOKEN.") from e
            if e.code not in (429, 500, 502, 503, 504) or i == tries - 1:
                raise BCCRError(f"BCCR API HTTP {e.code} for {path}") from e
        except urllib.error.URLError as e:
            if i == tries - 1:
                raise BCCRError(f"Cannot reach the BCCR API: {e.reason}") from e
        time.sleep(2 ** i)
    raise BCCRError("unreachable")


def series(code: str, start, end, tok: str) -> pd.Series:
    """One indicator as a date-indexed float Series."""
    body = _get(f"/indicadoresEconomicos/{code}/series",
                {"fechaInicio": pd.Timestamp(start).strftime("%Y/%m/%d"),
                 "fechaFin": pd.Timestamp(end).strftime("%Y/%m/%d"), "idioma": "ES"}, tok)
    rows = [(p["fecha"], p["valorDatoPorPeriodo"]) for d in body.get("datos", []) for p in d.get("series", [])]
    s = pd.Series({pd.Timestamp(f[:10]): v for f, v in rows}, dtype=float)
    return s.sort_index()


def fetch_monex(start, end, tok: str) -> pd.DataFrame:
    """MONEX sessions between start and end: date, vwap, low, high, volume_usd."""
    c = codes()
    cols = {k: series(code, start, end, tok) for k, code in c.items()}
    df = pd.DataFrame(cols)
    # Daily series carry weekends and holidays forward; a session is a day with trades.
    df = df[(df.trades.fillna(0) > 0) & df.vwap.notna()]
    df = df.rename(columns={"volume": "volume_usd"}).drop(columns="trades")
    df.index.name = "date"
    return df.reset_index()[["date", "vwap", "low", "high", "volume_usd"]]


def update(path: Path = ROOT / "data" / "monex.csv", overlap_days: int = 45) -> str:
    """Append new MONEX sessions to `path`. Returns a one-line status message."""
    tok = token()
    if not tok:
        raise BCCRError("No BCCR token: set BCCR_TOKEN or create .bccr_token (see README).")
    old = pd.read_csv(path, parse_dates=["date"])
    start = old.date.max() - pd.Timedelta(days=overlap_days)
    new = fetch_monex(start, pd.Timestamp.today().normalize(), tok)
    if new.empty:
        raise BCCRError("The BCCR API returned no MONEX sessions.")
    chk = old.merge(new, on="date", suffixes=("", "_api"))
    if len(chk):
        gap = (chk.vwap - chk.vwap_api).abs().max()
        if gap > 0.05:
            raise BCCRError(f"API VWAP differs from the bundled history by up to {gap:.2f} CRC on "
                            f"{len(chk)} overlapping sessions: check BCCR_MONEX_CODES.")
    out = (pd.concat([old[old.date < new.date.min()], new]).drop_duplicates("date", keep="last")
           .sort_values("date"))
    out.to_csv(path, index=False, date_format="%Y-%m-%d")
    added = len(out) - len(old)
    return f"BCCR API: {added} new session(s), data through {out.date.max().date()}"
