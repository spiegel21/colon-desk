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


def _fake_table(old):
    days = pd.bdate_range("2026-06-15", "2026-06-24")
    vw = {d: 453.0 + i * 0.1 for i, d in enumerate(days)}
    for d in days:
        if d in set(old.date):
            vw[d] = float(old.loc[old.date == d, "vwap"].iloc[0])
    vals = {"3439": vw, "3436": {d: v - 1 for d, v in vw.items()}, "3437": {d: v + 1 for d, v in vw.items()},
            "3446": dict.fromkeys(days, 2e7), "3441": dict.fromkeys(days, 50), "3434": dict.fromkeys(days, 1.0)}
    return days, vals


def _table_body(vals):
    inds = [{"codigoIndicador": c, "nombreIndicador": c,
             "series": [{"fecha": f"{d.date()}T00:00:00", "valorDatoPorPeriodo": v} for d, v in s.items()]}
            for c, s in vals.items()]
    return {"estado": True, "mensaje": "ok", "datos": [{"titulo": "MONEX", "indicadores": inds}]}


def test_bccr_one_table_request_and_overlap_check(monkeypatch, tmp_path):
    old = pd.read_csv(build.DATA / "monex.csv", parse_dates=["date"])
    days, vals = _fake_table(old)
    seen = []

    def fake_urlopen(req, timeout=0):
        seen.append(req)
        return _Resp(json.dumps(_table_body(vals)).encode())

    monkeypatch.setattr(bccr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("BCCR_TOKEN", "t0k")
    path = tmp_path / "monex.csv"
    old.to_csv(path, index=False, date_format="%Y-%m-%d")
    msg = bccr.update(path, dashboard=tmp_path / "none.json")
    new = pd.read_csv(path, parse_dates=["date"])
    assert new.date.max() == days[-1] and "3 new session" in msg
    assert len(seen) == 1 and "/cuadro/219/series" in seen[0].full_url
    assert seen[0].get_header("Authorization") == "Bearer t0k"
    assert "fechaInicio=2026%2F05%2F05" in seen[0].full_url

    # a second run within the hour does not call the API again
    assert "skipped" in bccr.update(path, dashboard=tmp_path / "none.json") and len(seen) == 1

    vals["3439"] = {d: v + 5 for d, v in vals["3439"].items()}           # wrong code -> refuse
    old.to_csv(path, index=False, date_format="%Y-%m-%d")
    with pytest.raises(bccr.BCCRError, match="differs"):
        bccr.update(path, dashboard=tmp_path / "none.json", force=True)


def test_bccr_backs_off_on_429(monkeypatch, tmp_path):
    old = pd.read_csv(build.DATA / "monex.csv", parse_dates=["date"])
    _, vals = _fake_table(old)
    calls, waits = [], []

    def fake_urlopen(req, timeout=0):
        calls.append(1)
        if len(calls) <= 2:
            raise bccr.urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "45"}, None)
        return _Resp(json.dumps(_table_body(vals)).encode())

    monkeypatch.setattr(bccr.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(bccr, "_sleep", waits.append)
    monkeypatch.setenv("BCCR_TOKEN", "t0k")
    path = tmp_path / "monex.csv"
    old.to_csv(path, index=False, date_format="%Y-%m-%d")
    assert "new session" in bccr.update(path, dashboard=tmp_path / "none.json")
    assert waits == [45, 45]                                    # honours Retry-After (> 10 s, 30 s)

    calls.clear()
    monkeypatch.setattr(bccr.urllib.request, "urlopen", lambda req, timeout=0: (_ for _ in ()).throw(
        bccr.urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)))
    with pytest.raises(bccr.BCCRError, match="rate-limiting"):
        bccr.update(path, dashboard=tmp_path / "none.json", force=True)


def test_dashboard_json_needs_no_api(monkeypatch, tmp_path):
    old = pd.read_csv(build.DATA / "monex.csv", parse_dates=["date"])
    rows = [[str(d.date()), 0, v + 1, v - 1, 0, v, 2e7, 40] for d, v in
            zip(old.date.tail(5), old.vwap.tail(5), strict=True)]
    rows.append(["2026-06-22", 0, 455.0, 453.0, 0, 454.0, 2e7, 40])
    js = tmp_path / "series.json"
    js.write_text(json.dumps({"series": {"monex": {
        "cols": ["date", "open", "high", "low", "close", "vwap", "volume", "trades"], "d": rows}}}))
    monkeypatch.setattr(bccr.urllib.request, "urlopen", lambda *a, **k: pytest.fail("API called"))
    monkeypatch.delenv("BCCR_TOKEN", raising=False)
    path = tmp_path / "monex.csv"
    old.to_csv(path, index=False, date_format="%Y-%m-%d")
    assert "Dashboard data" in bccr.update(path, dashboard=js)
    assert pd.read_csv(path).date.iloc[-1] == "2026-06-22"
