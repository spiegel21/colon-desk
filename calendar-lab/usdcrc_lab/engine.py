"""Backtest engine: the calendar rule, stops, the year-end variant and carry.

Accounting basis (fixed, never fitted):
  * USD 1M notional per full position; P&L never reinvested.
  * A position decided at session t earns VWAP_t -> VWAP_t+1.
  * Slippage 0.325 CRC per side on every change in position, at the session VWAP.
  * Annualised on 231 sessions a year (MONEX's real trading density).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .calendar import calendar_position

NOTIONAL = 1_000_000
COST_SIDE_CRC = 0.325
SESSIONS_PER_YEAR = 231.0
ANN = math.sqrt(SESSIONS_PER_YEAR)
TRAIN_FRAC = 0.60
I_CRC, I_USD = 0.025, 0.035
TRAIL_GRID = [None, *range(10, 151, 10)]
FLOOR_GRID = [None, *range(20, 201, 10)]


# --------------------------------------------------------------------------- #
# positions
# --------------------------------------------------------------------------- #
def pos_calendar(df: pd.DataFrame) -> np.ndarray:
    return calendar_position(df.td_to_iva.to_numpy())


def episodes(pos):
    """Maximal runs of the same-signed position: (start, end_inclusive, sign)."""
    pos = np.asarray(pos, float)
    out, i, n = [], 0, len(pos)
    while i < n:
        s = np.sign(pos[i])
        j = i
        while j + 1 < n and np.sign(pos[j + 1]) == s:
            j += 1
        out.append((i, j, s))
        i = j + 1
    return out


def apply_exit(pos, vwap, trail=None, floor=None):
    """Flatten the rest of an episode once the running P&L from the entry VWAP
    gives back `trail` bps from its peak (armed once the peak is positive) or
    falls to -`floor` bps. Observed at each session's VWAP, so it is causal."""
    pos = np.asarray(pos, float)
    v = np.asarray(vwap, float)
    out = pos.copy()
    for a, b, s in episodes(pos):
        if s == 0:
            continue
        entry, peak = v[a], 0.0
        for t in range(a + 1, b + 1):
            r = s * (v[t] / entry - 1) * 1e4
            peak = max(peak, r)
            if (trail is not None and peak > 0 and peak - r >= trail) or (floor is not None and r <= -floor):
                out[t:b + 1] = 0.0
                break
    return out


def override_long_leg(df, base, month, value):
    """Replace the long episode that starts in `month` with `value`."""
    p = np.asarray(base, float).copy()
    mo = df.date.dt.month.to_numpy()
    for a, b, s in episodes(base):
        if s > 0 and mo[a] == month:
            p[a:b + 1] = value
    return p


def stops_per_episode(df, base, pos, trail=30, floor=40):
    """Stops run per calendar episode of `base`, so the reference resets at every deadline."""
    out = np.asarray(pos, float).copy()
    if trail is None and floor is None:
        return out
    v = df.vwap.to_numpy()
    for a, b, _ in episodes(base):
        out[a:b + 1] = apply_exit(out[a:b + 1], v[a:b + 1], trail=trail, floor=floor)
    return out


# --------------------------------------------------------------------------- #
# P&L and statistics
# --------------------------------------------------------------------------- #
def dollars(pos, df):
    """Daily net P&L in USD (last session dropped: it has no next VWAP)."""
    pos = pd.Series(np.asarray(pos, float))
    turn = pos.diff().abs()
    turn.iloc[0] = abs(pos.iloc[0])
    r = df.vwap.pct_change().shift(-1).reset_index(drop=True)
    pnl = pos * NOTIONAL * r
    cost = turn * NOTIONAL * COST_SIDE_CRC / df.vwap.reset_index(drop=True)
    return (pnl - cost).dropna(), turn


def stat(pos, df):
    df = df.reset_index(drop=True)
    net, turn = dollars(pos, df)
    cum = net.cumsum()
    yrs = len(net) / SESSIONS_PER_YEAR
    bps = net / (NOTIONAL / 1e4)
    return {"total_usd": round(float(net.sum())), "per_year_usd": round(float(net.sum() / yrs)),
            "sharpe": round(float(bps.mean() / bps.std() * ANN), 2),
            "roundtrips_yr": round(float(turn.sum() / 2 / yrs), 1),
            "win_rate": round(float((net > 0).mean() * 100), 1),
            "maxdd_usd": round(float((cum - cum.cummax()).min()))}


def daily_carry(pos, df, i_crc=I_CRC, i_usd=I_USD):
    """(net incl. position carry, deposit interest on the capital, index)."""
    net, _ = dollars(pos, df)
    idx = net.index
    days = (df.date.shift(-1) - df.date).dt.days.reindex(idx).to_numpy(float)
    p = np.asarray(pos, float)[idx]
    carry = p * NOTIONAL * (i_usd - i_crc) * days / 365.0
    dep = NOTIONAL * i_crc * days / 365.0
    return net.to_numpy() + carry, dep, idx


def metrics(x, dep):
    yrs = len(x) / SESSIONS_PER_YEAR
    bps = x / (NOTIONAL / 1e4)
    cum, cum_d = np.cumsum(x), np.cumsum(x + dep)
    return {"sessions": len(x),
            "pnl_per_yr_usd": round(float(x.sum() / yrs)),
            "return_pct": round(float(x.sum() / yrs / NOTIONAL * 100), 2),
            "return_incl_deposits_pct": round(float((x + dep).sum() / yrs / NOTIONAL * 100), 2),
            "sharpe": round(float(bps.mean() / bps.std(ddof=1) * ANN), 2),
            "maxdd_usd": round(float((cum - np.maximum.accumulate(cum)).min())),
            "maxdd_incl_deposits_usd": round(float((cum_d - np.maximum.accumulate(cum_d)).min()))}


def carry_windows(pos, df, k):
    x, dep, idx = daily_carry(pos, df)
    tr = idx < k
    return {"train": metrics(x[tr], dep[tr]), "validation": metrics(x[~tr], dep[~tr]),
            "full": metrics(x, dep)}


def optimise(df, base, entry, k):
    """Trail x floor grid maximising TRAINING Sharpe (FX + carry, net of slippage)."""
    best = None
    for tr in TRAIL_GRID:
        for fl in FLOOR_GRID:
            w = carry_windows(stops_per_episode(df, base, entry, tr, fl), df, k)
            row = {"trail": tr, "floor": fl, "train_sharpe": w["train"]["sharpe"],
                   "validation_sharpe": w["validation"]["sharpe"]}
            if best is None or row["train_sharpe"] > best["train_sharpe"]:
                best = row
    return best
