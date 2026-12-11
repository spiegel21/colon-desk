"""Build the Calendar Lab page from data/monex.csv (and data/intervention.csv)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import engine as E
from .calendar import session_calendar, switch_schedule, td_to_iva

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SITE = ROOT / "site"
TEMPLATE = Path(__file__).resolve().parent / "template.html"


def frame() -> tuple[pd.DataFrame, pd.DatetimeIndex, np.ndarray]:
    df = pd.read_csv(DATA / "monex.csv", parse_dates=["date"]).dropna(subset=["vwap"])
    df = df.sort_values("date").drop_duplicates("date").reset_index(drop=True)
    sessions = session_calendar(df.date)
    td = td_to_iva(sessions)
    df["td_to_iva"] = td[: len(df)]
    return df, sessions, td


def export(df):
    data = {"d": [str(x.date()) for x in df.date], "v": df.vwap.round(4).tolist(),
            "h": df.high.round(4).tolist(), "l": df.low.round(4).tolist(),
            "td": df.td_to_iva.astype(int).tolist()}
    end = df.date.max()
    i5 = int((df.date < end - pd.DateOffset(years=5)).sum())
    s = df.iloc[i5:].reset_index(drop=True)
    base = E.pos_calendar(s)
    # Same convention as the page: the window starts flat and the first leg is entered at
    # the window's first VWAP, so legs cut by the start are simulated from there.
    ye = E.stops_per_episode(s, base, E.override_long_leg(s, base, 11, -1.0))
    ref = {"start": str(s.date.min().date()), "end": str(end.date()), "n": len(s),
           "base": E.stat(base, s), "t30f40": E.stat(E.apply_exit(base, s.vwap, 30, 40), s),
           "yearend": E.stat(ye, s)}
    return data, ref


def halfmonth_flows(df) -> list[dict]:
    """Average official USD flows ($M/session) and VWAP moves by half-month."""
    path = DATA / "intervention.csv"
    x = df.copy()
    x["r_bps"] = x.vwap.pct_change().shift(-1) * 1e4
    if path.exists():
        x = x.merge(pd.read_csv(path, parse_dates=["date"]), on="date", how="left")
    cols = [c for c in ("bccr_own_net_usd", "spnb_net_usd", "off_net_usd") if c in x]
    x["m"], x["half"] = x.date.dt.month, np.where(x.date.dt.day <= 15, 1, 2)
    g = x.groupby(["m", "half"])
    moves = g.r_bps.mean().round(2)
    flows = g[cols].mean().div(1e3).round(2) if cols else None
    return [{"month": int(m), "half": int(h), "move_bps": float(moves.loc[(m, h)]),
             **({c: float(flows.loc[(m, h), c]) for c in cols} if cols else {})}
            for m, h in moves.index]


def yearend_summary(df, k):
    base = E.pos_calendar(df)
    prod = E.stops_per_episode(df, base, base)
    ye = E.stops_per_episode(df, base, E.override_long_leg(df, base, 11, -1.0))
    n_p, _ = E.dollars(prod, df)
    n_y, _ = E.dollars(ye, df)
    d = df.date.iloc[n_p.index].reset_index(drop=True)
    t = pd.DataFrame({"y": d.dt.year, "m": d.dt.month, "p": n_p.values, "ye": n_y.values})
    nd = t[t.m.isin([11, 12])].groupby("y")[["p", "ye"]].sum()
    full = nd.loc[[y for y in nd.index if ((t.y == y) & (t.m == 12)).sum() > 15
                   and ((t.y == y) & (t.m == 11)).sum() > 15]]
    delta = full.ye - full.p
    test = {"years": [int(y) for y in full.index], "improved": int((delta > 0).sum()), "n": len(delta),
            "mean_delta_usd": round(float(delta.mean())),
            "t_stat": round(float(delta.mean() / delta.std(ddof=1) * np.sqrt(len(delta))), 2)}

    def win(p, w):
        return E.stat(p[:k], df.iloc[:k]) if w == "is" else E.stat(p[k:], df.iloc[k:])

    return {"flows": halfmonth_flows(df), "test": test, "split": str(df.date.iloc[k].date()),
            "span": f"{df.date.min().year}–{df.date.max().year}",
            "is": {"p": win(prod, "is"), "y": win(ye, "is")}, "oos": {"p": win(prod, "oos"), "y": win(ye, "oos")}}


def compare_summary(df, k):
    base = E.pos_calendar(df)
    ye = E.override_long_leg(df, base, 11, -1.0)
    b2, b3 = E.optimise(df, base, base, k), E.optimise(df, base, ye, k)
    S = {"1_calendar": base,
         "2_calendar_stops_prod": E.stops_per_episode(df, base, base, 30, 40),
         "2_calendar_stops_opt": E.stops_per_episode(df, base, base, b2["trail"], b2["floor"]),
         "3_yearend_stops_prod": E.stops_per_episode(df, base, ye, 30, 40),
         "3_yearend_stops_opt": E.stops_per_episode(df, base, ye, b3["trail"], b3["floor"]),
         "4_yearend": ye}
    return {"split": str(df.date.iloc[k].date()), "i_crc": round(E.I_CRC * 100, 6), "i_usd": round(E.I_USD * 100, 6),
            "opt": {"c": {"trail": b2["trail"], "floor": b2["floor"]}, "y": {"trail": b3["trail"], "floor": b3["floor"]}},
            "v": {key: E.carry_windows(p, df, k)["validation"] for key, p in S.items()}}


def build(source: str = "", out: Path | None = None) -> Path:
    df, sessions, td = frame()
    k = int(len(df) * E.TRAIN_FRAC)
    data, ref = export(df)
    last = df.date.max()
    meta = {"source": source, "first": str(df.date.min().date()), "last": str(last.date()),
            "schedule": switch_schedule(sessions, td, last + pd.Timedelta(days=1), yearend=True)[:26],
            "schedule_prod": switch_schedule(sessions, td, last + pd.Timedelta(days=1), yearend=False)[:26]}
    html = TEMPLATE.read_text(encoding="utf-8")
    for key, val in (("DATA", data), ("REF", ref), ("YE", yearend_summary(df, k)),
                     ("SC", compare_summary(df, k)), ("META", meta)):
        html = html.replace(f"/*__{key}__*/", json.dumps(val, separators=(",", ":")), 1)
    out = Path(out) if out else SITE / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out
