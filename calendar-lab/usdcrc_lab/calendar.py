"""Trading calendar and the IVA / quincena deadline anchor.

The calendar rule is short USD from CAL_PRE sessions before the mid-month IVA
deadline through the deadline itself, and long USD otherwise. The deadline is
the first MONEX session on or after the 15th.

For dates covered by the price data, sessions are the dates that actually traded,
so weekends and holidays are handled exactly. For dates after the last session,
sessions are Monday to Friday minus the Costa Rica public holidays below. Check
those against MONEX's own trading calendar before trading on them.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

IVA_DAY = 15
CAL_PRE = 6


def _easter(y: int) -> dt.date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month = (h + l_ - 7 * m + 114) // 31
    day = (h + l_ - 7 * m + 114) % 31 + 1
    return dt.date(y, month, day)


def cr_holidays(year: int) -> list[dt.date]:
    """Costa Rica public holidays on which MONEX is normally closed."""
    e = _easter(year)
    fixed = [(1, 1), (4, 11), (5, 1), (7, 25), (8, 2), (8, 15), (8, 31), (9, 15), (12, 1), (12, 25)]
    return [dt.date(year, m, d) for m, d in fixed] + [e - dt.timedelta(days=3), e - dt.timedelta(days=2)]


def future_sessions(after: pd.Timestamp, months: int = 15) -> pd.DatetimeIndex:
    """Expected MONEX sessions after `after` (Mon-Fri minus CR holidays)."""
    start = (pd.Timestamp(after) + pd.Timedelta(days=1)).normalize()
    end = start + pd.DateOffset(months=months)
    hol = {d for y in range(start.year, end.year + 1) for d in cr_holidays(y)}
    days = pd.bdate_range(start, end)
    return pd.DatetimeIndex([d for d in days if d.date() not in hol])


def session_calendar(dates, months_ahead: int = 15) -> pd.DatetimeIndex:
    """Traded sessions from the data, extended with the expected future sessions."""
    hist = pd.DatetimeIndex(pd.to_datetime(sorted(pd.unique(pd.Series(dates))))).normalize()
    return hist.append(future_sessions(hist.max(), months_ahead))


def td_to_iva(sessions: pd.DatetimeIndex) -> np.ndarray:
    """Signed session distance from each session to its month's IVA anchor.

    Positive before the deadline, 0 on it, negative after.
    """
    s = pd.Series(np.arange(len(sessions)), index=sessions)
    ym = sessions.year * 100 + sessions.month
    anchor = {}
    for key in np.unique(ym):
        sub = s[(ym == key) & (sessions.day >= IVA_DAY)]
        anchor[key] = sub.iloc[0] if len(sub) else np.nan
    a = np.array([anchor[k] for k in ym], float)
    return a - np.arange(len(sessions))


def calendar_position(td) -> np.ndarray:
    """-1 (short USD) inside the window, +1 (long USD) otherwise."""
    td = np.asarray(td, float)
    return np.where((td >= 0) & (td <= CAL_PRE), -1.0, 1.0)


def switch_schedule(sessions: pd.DatetimeIndex, td: np.ndarray, start, yearend: bool = True) -> list[dict]:
    """Future switch dates of the calendar rule from `start` on.

    Each switch is one trade at that session's VWAP. With `yearend`, the long leg
    that starts after the November deadline is skipped: the book stays short until
    the December deadline.
    """
    pos = calendar_position(td)
    if yearend:
        for i in range(1, len(pos)):
            if pos[i] > 0 and pos[i - 1] < 0 and sessions[i].month == 11:
                j = i
                while j < len(pos) and pos[j] > 0:
                    pos[j] = -1.0
                    j += 1
    out = []
    for i in range(1, len(pos)):
        if sessions[i] >= pd.Timestamp(start) and pos[i] != pos[i - 1]:
            out.append({"date": str(sessions[i].date()), "to": "short" if pos[i] < 0 else "long"})
    return out
