"""Engine, calendar and BCCR client tests (no network)."""
import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from usdcrc_lab import bccr, build
from usdcrc_lab import engine as E
from usdcrc_lab.calendar import session_calendar, switch_schedule, td_to_iva


def test_switch_dates_known_months():
    ses = session_calendar(pd.bdate_range("2026-10-01", "2026-12-04"))
    sw = switch_schedule(ses, td_to_iva(ses), "2026-12-05", yearend=True)
    d = {(r["date"], r["to"]) for r in sw}
    assert ("2026-12-16", "long") in d                 # year-end book is already short
    assert ("2026-12-07", "short") not in d            # ...so no trade on 7 Dec
    assert ("2027-09-07", "short") in d and ("2027-09-17", "long") in d   # 15 Sep holiday
    assert ("2027-11-05", "short") in d and ("2027-12-16", "long") in d
    assert ("2027-11-16", "long") not in d             # skipped November long leg
    prod = {(r["date"], r["to"]) for r in switch_schedule(ses, td_to_iva(ses), "2026-12-05", yearend=False)}
    assert ("2026-12-07", "short") in prod and ("2027-11-16", "long") in prod


def test_apply_exit_floor_and_trail():
    v = pd.Series([100, 99.5, 99.0, 98.0])                    # short gains 50, 100, 200 bps
    assert list(E.apply_exit(-np.ones(4), v, trail=30)) == [-1, -1, -1, -1]
    v = pd.Series([100, 99.0, 99.5, 99.6])                    # short: +100 then gives back 50
    assert list(E.apply_exit(-np.ones(4), v, trail=30)) == [-1, -1, 0, 0]
    v = pd.Series([100, 100.5, 100.2])                        # short: -50 bps -> floor 40
    assert list(E.apply_exit(-np.ones(3), v, floor=40)) == [-1, 0, 0]


def test_bundled_build_reproduces_reference():
    df, _, _ = build.frame()
    df = df[df.date <= "2026-06-19"].reset_index(drop=True)
    k = int(len(df) * E.TRAIN_FRAC)
    sc = build.compare_summary(df, k)
    assert sc["opt"] == {"c": {"trail": 30, "floor": 40}, "y": {"trail": 30, "floor": 80}}
    assert sc["v"]["3_yearend_stops_prod"]["sharpe"] == 4.07


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_bccr_client_parses_series(monkeypatch, tmp_path):
    days = pd.bdate_range("2026-06-15", "2026-06-24")
    vw = {d: 453.0 + i * 0.1 for i, d in enumerate(days)}
    old = pd.read_csv(build.DATA / "monex.csv", parse_dates=["date"])
    for d in days:
        if d in set(old.date):
            vw[d] = float(old.loc[old.date == d, "vwap"].iloc[0])
    vals = {"3439": vw, "3436": {d: v - 1 for d, v in vw.items()}, "3437": {d: v + 1 for d, v in vw.items()},
            "3446": {d: 2e7 for d in days}, "3441": {d: 50 for d in days}}
    seen = []

    def fake_urlopen(req, timeout=0):
        seen.append(req)
        code = req.full_url.split("/indicadoresEconomicos/")[1].split("/")[0]
        series = [{"fecha": f"{d.date()}T00:00:00", "valorDatoPorPeriodo": v} for d, v in vals[code].items()]
        body = {"estado": True, "mensaje": "ok", "datos": [{"codigoIndicador": code, "series": series}]}
        return _Resp(json.dumps(body).encode())

    monkeypatch.setattr(bccr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("BCCR_TOKEN", "t0k")
    path = tmp_path / "monex.csv"
    old.to_csv(path, index=False, date_format="%Y-%m-%d")
    msg = bccr.update(path)
    new = pd.read_csv(path, parse_dates=["date"])
    assert new.date.max() == days[-1] and "3 new session" in msg
    assert seen[0].get_header("Authorization") == "Bearer t0k"
    assert "fechaInicio=2026%2F05%2F05" in seen[0].full_url

    vals["3439"] = {d: v + 5 for d, v in vw.items()}           # wrong code -> refuse
    old.to_csv(path, index=False, date_format="%Y-%m-%d")
    with pytest.raises(bccr.BCCRError, match="differs"):
        bccr.update(path)
