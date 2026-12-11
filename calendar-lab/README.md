# USD/CRC Calendar Lab

An interactive backtest of the USD/CRC calendar (quincena) strategy on MONEX,
with the latest data pulled from the Banco Central de Costa Rica's SDDE REST API.

**The rule.** Be short USD from 6 MONEX sessions before the mid-month IVA
deadline through the deadline itself, and long USD the rest of the month. The
deadline is the first session on or after the 15th. The **year-end variant**
skips the long leg after the November deadline and stays short until the
December deadline. The production exits are a 30 bps trailing stop and a 40 bps
hard floor per leg.

Everything runs in the browser once the page is built: change the window, the
exits, flipping on a stop, the year-end variant, months and legs, costs and
deposit carry. The page has these tabs:

- **Strategy comparison:** four strategies on a train/validation split, with the stops tuned on training only.
- **Trades**, **After the stop**, **Seasonality**, **Year end**, **Add-on comparison**, **Stop sweep** and **By year**.
- **Schedule:** the upcoming switch dates for production and the year-end variant.

**Live:** https://spiegel21.github.io/colon-desk/lab/ is rebuilt with the dashboard on
every weekday refresh (see `.github/workflows/refresh.yml` at the repo root).

## Run locally

```bash
cd calendar-lab
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m usdcrc_lab            # fetch from BCCR, build site/index.html, open the browser
```

| Command | What it does |
|---|---|
| `python -m usdcrc_lab --offline` | Builds from the bundled history, no token needed |
| `python -m usdcrc_lab --serve 8000` | Serves the page on localhost:8000 |
| `python -m usdcrc_lab --out PATH` | Writes the page somewhere else (the deploy uses `../site/lab/index.html`) |

The page loads Plotly from cdnjs.cloudflare.com; if your network blocks it the
charts won't draw.

## BCCR token

1. Register on the BCCR *Indicadores Económicos* site.
2. Go to **Mi Perfil → Generar token**.
3. Use the same token as the dashboard: the `BCCR_TOKEN=` line in the repo-root `.env`
   works, as do a `BCCR_TOKEN` environment variable or a `calendar-lab/.bccr_token`
   file. All are git-ignored; never commit the token.

The client calls

```
GET https://apim.bccr.fi.cr/SDDE/api/Bccr.GE.SDDE.Publico.Indicadores.API/cuadro/219/series
    ?fechaInicio=yyyy/mm/dd&fechaFin=yyyy/mm/dd&idioma=ES
Authorization: Bearer <token>
```

These are the indicators it reads, from table 219, "Resumen de negociación en MONEX":

| Code | Series |
|---|---|
| 3439 | Weighted average (VWAP) |
| 3436 | Minimum |
| 3437 | Maximum |
| 3446 | Amount traded (USD) |
| 3441 | Number of trades |

Where new sessions come from, in order:

1. The dashboard's `site/data/series.json` (written by `../fetch.py`), when it is at least
   as recent as `data/monex.csv`. No API call; this is what the daily deploy uses.
2. One request for the whole table 219 (not one per indicator), at most once an hour
   (`--refresh` forces it). On HTTP 429 it waits for `Retry-After`, or 10 → 30 → 60 → 120 s.

Days with no trades are dropped. New data overlapping the stored history must
match its VWAP to within 0.05 CRC, or the update stops rather than mix series; if
BCCR renumbers the indicators, set
`BCCR_MONEX_CODES="vwap=3439,low=3436,high=3437,volume=3446,trades=3441"`.

If the API is down or the token is missing, the lab still builds from the data
already in `data/monex.csv` and says so in the footer.

Reference: BCCR, *Estándar electrónico para usar el nuevo SDDE* (April 2025).

## Data

| File | Contents |
|---|---|
| `data/monex.csv` | MONEX sessions since Dec 2014: date, VWAP, low, high, USD volume. New sessions are appended. |
| `data/intervention.csv` | BCCR's daily official USD flows, Dec 2014 to Jun 2026, from table 1587. Used only for the half-month flow chart on the Year end tab. |

## Accounting

All results use the same accounting:

- USD 1M notional, never reinvested.
- A position decided at session *t* earns VWAP*t* → VWAP*t+1*.
- Slippage is 0.325 CRC per side on every change in position.
- Results are annualised on 231 sessions a year.
- Stops are checked at each session's VWAP, measured from the leg's entry VWAP, and reset at every deadline.
- The optional deposit carry is CRC 2.5% / USD 3.5%. You can change it in the page.

The footer checks that the browser engine reproduces the Python numbers.

## Calendar caveat

For dates after the last session in the data, the calendar assumes MONEX trades
Monday to Friday except on these Costa Rica holidays:

- 1 Jan, 11 Apr, 1 May, 25 Jul, 2 Aug, 15 Aug, 31 Aug, 15 Sep, 1 Dec and 25 Dec
- Holy Thursday and Good Friday

Check upcoming switch dates against MONEX's own trading calendar.

## Tests

```bash
pip install pytest && python -m pytest -q tests
```

This is a research tool, not investment advice.
