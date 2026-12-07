# Bavni Pari — Undervalued US Stocks

*Бавни пари* ("slow money"): a value-investing screen for large US companies, published with GitHub Pages.

It estimates what each company is worth, lists the ones trading **at least 30% below** that value, and runs five safety checks to weed out value traps.

## How it works

1. **Universe** — ~170 large, established US companies (market cap over $1B, listed 10+ years).
2. **Fair value** — the median of three estimates, all on 3-year averages:
   - **DCF:** free cash flow grown at its own capped rate, discounted at 9%, minus net debt.
   - **Earnings power:** after-tax operating profit with zero growth, minus net debt.
   - **Peer price:** sector median EV/EBIT applied to the company.
   - Banks and insurers use justified P/B and peer P/E instead.
3. **Undervalued** — margin of safety of 30% or more, with at least 2 of the 3 methods valuing it above the price.
4. **Safety checks** — profitable with positive cash flow, Piotroski F-score ≥ 5/9, manageable debt, under 2% a year dilution, not down 40%+ in a year. Cheap stocks that fail are listed separately with a warning.

All details are on the page itself and in `screener/undervalued_stocks.py`.

## Layout

| Path | What |
|---|---|
| `site/` | The published site (`index.html`, CSS, `data/*.json`) |
| `screener/undervalued_stocks.py` | The screener |
| `.github/workflows/pages.yml` | Scheduled scans + Pages deploy |
| `.github/workflows/retry-failed.yml` | Hourly re-run of failed workflow runs |

## Automation

| When (UTC) | What |
|---|---|
| Mon–Fri 22:30 | **Quick scan:** fresh prices, last full scan's fundamentals → `site/data/daily.json` |
| Saturday 06:00 | **Full scan:** re-reads every company's statements → `site/data/weekly.json` (and removes `daily.json`) |
| Every push to `main` | Redeploy the site |
| Hourly | Re-run the latest run of any workflow that failed (up to 3 attempts, within 48h) |

The page uses `daily.json` when it's newer than `weekly.json`.

A scan aborts without writing anything if fewer than 85% of tickers return data, e.g. when Yahoo is rate-limiting. The retry job then tries again later. Pages deploys are attempted three times in the same run before the run fails.

Run a scan by hand from **Actions → Scan & deploy → Run workflow**, choosing full, quick or none.

## Local use

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python screener/undervalued_stocks.py --output site/data/weekly.json        # full
.venv/bin/python screener/undervalued_stocks.py --quick --output site/data/daily.json # prices only
npm start   # serves site/ at http://localhost:8000
```

## One-time GitHub setup

**Settings → Pages → Build and deployment → Source: GitHub Actions.**

---

Not financial advice. Data from Yahoo Finance via `yfinance`; estimates use past results and simple assumptions and can be wrong.
