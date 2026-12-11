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
| `backtest/` | The backtest: replays the bot over any past period (see below) |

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

A stock with no trade for more than 7 days is skipped as delisted or suspended, so it is never scored at a stale price. Share counts include every share class (Yahoo's `impliedSharesOutstanding`): `sharesOutstanding` counts only one class for companies like GOOGL, BRK-B, META and V, which inflated their fair value per share.

Run a scan by hand from **Actions → Scan & deploy → Run workflow**, choosing full, quick or none.

## The bot

`trader/trade.py` trades a paper (demo) [Alpaca](https://alpaca.markets/) account from the latest scan. It also writes `site/data/portfolio.json`, which the **The bot** page (`site/bot/`) shows.

- **Buys** the "undervalued and safe" stocks, the same amount in each (`WEIGHTING`). No stock gets more than 20% of the account, and 5% always stays in cash. In backtests, sizing by discount did no better: the deepest discounts are often the shakiest estimates.
- **Holds** a stock while its discount is 10–30% and it still passes the safety checks. It isn't topped up.
- **Sells all of a stock** when its discount drops below 10%, it clearly fails a safety check, or it leaves the screen.
- **Never sells a stock it owns just because the price fell.** The falling-knife check only blocks new buys: in backtests, selling after big falls meant selling near the bottom (March 2020).
- **Gives owned stocks slack** on the other safety checks (`HOLD_LIMITS` in `trader/trade.py`: e.g. F-score 4/9 instead of 5/9). This stops a stock that sits on a limit being sold and bought back day after day. Missing data, or a ticker the scan couldn't fetch that day, never triggers a sale.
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

## Backtest

`backtest/backtest.py` replays the bot over any past period, checking every trading day. It rebuilds each night's scan from the 10-K figures SEC EDGAR had published by that date, at that day's close, then runs the bot's own `plan()` against a simulated $100k account, filled at the next open.

```bash
npm run backtest -- --start 2021-12-10 --end 2026-12-10              # current rules
npm run backtest -- --start 2021-12-10 --end 2026-12-10 --rules old  # without the hold slack
```

Options: `--cash` (default 100000), `--cost` (spread per trade, default 0.0005), `--out`. Downloaded data is cached in `backtest/.cache/` (prices for 20 hours, EDGAR for 7 days). CSVs go to `backtest/results/<start>_<end>/`. Both folders are git-ignored.

| File | What |
|---|---|
| `summary.csv` | Bot vs S&P 500 (SPY) vs VWCE: total, yearly and annualised returns in USD and EUR, volatility, worst drop, trade stats |
| `daily.csv` | Every day: the three account values, cash, positions, picks and holdings |
| `trades.csv` | Every order with the discount, fair values, safety checks and statements behind it, and the profit on sells |
| `round_trips.csv` | Each position from first buy to final sell, with its return against SPY over the same days |
| `scans.csv` | Every stock on every day: price, fair value, discount, tier, failed checks, held or not |

Results, the rule experiments behind the current bot rules, and what they say about the strategy: [`backtest/ANALYSIS.md`](backtest/ANALYSIS.md).

Limits: the stock list is today's, so it leans towards companies that survived. The backtest uses annual 10-K figures, while the live screener also uses Yahoo's latest-quarter numbers; on the same day about 95% of stocks get the same verdict. V and BRK-B report share counts only per class, so they're left out. Companies with finance arms (F, GM, DE, CAT) have part of their debt missing. SEC asks automated clients to identify themselves: set `SEC_USER_AGENT="name email"` in `.env`.

## One-time GitHub setup

**Settings → Pages → Build and deployment → Source: GitHub Actions.**

---

Not financial advice. Data from Yahoo Finance via `yfinance`; estimates use past results and simple assumptions and can be wrong.
