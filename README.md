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
| `.github/workflows/trade.yml` | The paper-trading bot, Mon–Fri 15:30 UTC |
| `.github/workflows/deploy.yml` | Pages deploy, shared by the scan and the bot |
| `.github/workflows/retry-failed.yml` | Hourly re-run of failed workflow runs |
| `trader/trade.py` | The bot |

## Automation

| When (UTC) | What |
|---|---|
| Mon–Fri 22:30 | **Quick scan:** fresh prices, last full scan's fundamentals → `site/data/daily.json` |
| Saturday 06:00 | **Full scan:** re-reads every company's statements → `site/data/weekly.json` (and removes `daily.json`) |
| Mon–Fri 15:30 | **Trade:** the bot trades from last night's scan → `site/data/portfolio.json` |
| Every push to `main` | Redeploy the site |
| Hourly | Re-run the latest run of any workflow that failed (up to 3 attempts, within 48h) |

The page uses `daily.json` when it's newer than `weekly.json`.

A scan aborts without writing anything if fewer than 85% of tickers return data, e.g. when Yahoo is rate-limiting. The retry job then tries again later. Pages deploys are attempted three times in the same run before the run fails.

Run a scan by hand from **Actions → Scan & deploy → Run workflow**, choosing full, quick or none.

## The bot

`trader/trade.py` trades a paper (demo) [Alpaca](https://alpaca.markets/) account from the latest scan. It also writes `site/data/portfolio.json`, which the **The bot** page (`site/bot/`) shows.

- **Buys** the "undervalued and safe" stocks, sized in proportion to their discount. No stock gets more than 20% of the account, and 5% always stays in cash.
- **Holds** a stock while its discount is 10–30% and it still passes the safety checks. It isn't topped up.
- **Sells all of a stock** when its discount drops below 10%, it fails a safety check, or it leaves the screen.
- **Resizes** a pick only when it drifts more than 25% from its target.
- **Runs** Mon–Fri at 15:30 UTC (`.github/workflows/trade.yml`). It sells first, then buys. When the market is closed it only updates the page.
- **Refuses live keys:** it only accepts keys starting with `PK` (paper).

Setup: create a paper account at Alpaca and generate API keys under *Paper Trading*. Then add two repository secrets under **Settings → Secrets and variables → Actions**: `ALPACA_KEY` and `ALPACA_SECRET`.

Try it without an account:

```bash
.venv/bin/python trader/trade.py --simulate        # the plan for $100k of cash
```

Run it by hand from **Actions → Trade → Run workflow**. Choose `trade`, or `snapshot` to refresh the page without trading.

## Local use

```bash
npm run setup        # once: creates .venv and installs the Python packages
npm start            # serves site/ at http://localhost:8000
npm run scan         # full scan        → site/data/weekly.json
npm run scan:quick   # prices only      → site/data/daily.json
```

The bot reads its Alpaca keys from `.env` in the repo root. Copy `.env.example` to `.env` and fill it in; git ignores `.env`. Real environment variables take priority, which is how CI passes its secrets.

```bash
npm run bot:plan     # no account needed: the plan for $100k of cash
npm run bot:check    # reads your paper account, shows the plan, updates the bot page; places no orders
npm run bot          # trades for real on the paper account (if the US market is open)
```

`bot:check` and `bot` rewrite `site/data/portfolio.json`. Commit it, or discard it with `git checkout site/data/portfolio.json`, so the next CI update doesn't conflict. CI and local runs trade the same account. That's safe, because the bot only fixes the difference between what it holds and its targets, but don't run both at the same moment.

## One-time GitHub setup

**Settings → Pages → Build and deployment → Source: GitHub Actions.**

---

Not financial advice. Data from Yahoo Finance via `yfinance`; estimates use past results and simple assumptions and can be wrong.
