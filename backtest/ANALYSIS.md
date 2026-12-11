# Bavni Pari backtest analysis

*December 2026. Produced with `backtest/backtest.py` (see the [README](../README.md#backtest)).*

## Summary

With the rules adopted in December 2026, $100,000 invested on 1 Aug 2019 would have grown to **$281,696 (+181.7%) by 10 Dec 2026**, against +162.5% for the S&P 500 and +123.3% for VWCE. The bot's rules as they stood before this analysis made +112.8%.

- **Where it wins:** falling and sideways markets. In 2022 it was −0.6% while both indexes lost 17%, and in 2025–26 it made +49% against +22% and +27%.
- **Where it loses:** rallies led by a few large tech companies. In 2023–24 it made +12% against +57% for the S&P 500, because the screen never rates those stocks as cheap.
- **Rule changes adopted:** a price fall alone no longer sells a stock the bot owns, owned stocks get slack on the other safety checks, and each pick gets the same amount of money.
- **Bugs fixed in the screener:** share counts for companies with several share classes (GOOGL's fair value was 2.1× too high), and stocks that stopped trading are now skipped.

The result comes from one 7.4-year period and a stock list chosen in 2026, so it is probably flattered. Read it as "competitive with the index over a full cycle, with a very different path", not as a forecast.

## How the backtest works

The backtest replays the bot on every US trading day, using only information that existed on that day. It runs the screener's own scoring and the bot's own trading rules, so a change to either shows up in the results.

1. **Statements:** annual 10-K figures from SEC EDGAR, each with the date it was filed. A scan on a given day sees only the filings published by then, so there is no look-ahead and no guessed reporting lag.
2. **Prices:** daily Yahoo prices, adjusted for splits. A stock's 12-month return, dividend yield and market value are computed as of each day.
3. **The scan:** each night, every stock gets the screener's fair value, discount, safety checks and verdict, exactly as the live screener would compute them.
4. **Trading:** the next morning the bot's `plan()` runs against a simulated account, filled at the open with a 0.05% cost per trade. It sells first, then buys with the cash above its 5% buffer. Dividends are paid into cash, and a stock that stops trading is sold at its last price.
5. **Benchmarks:** the same starting money in SPY (S&P 500, dividends reinvested), bought at the same open, and in VWCE (Vanguard FTSE All-World, accumulating, Xetra) at that day's close, converted from EUR at the EUR/USD rate.

**Validation:** the rebuilt scan for 9 Dec 2026 was compared with the live screener's scan. 155 of 164 stocks got the same verdict (94.5%), and discounts differed by a median of 3.7 points. The gap comes from the live screener also using Yahoo's latest-quarter figures, while the backtest has only the annual 10-K. Before the comparison, the SEC line items were mapped to Yahoo's figures one by one (debt including leases, capital spending including oil and gas, interest expense and so on).

## Results by period

The current rules beat the old rules in every key period, and beat both indexes in three of the four. Each row starts fresh with $100,000.

| Period | Bot, current rules | Bot, old rules | S&P 500 | VWCE | Worst drop: bot / S&P |
| --- | --- | --- | --- | --- | --- |
| Aug 2019 – Dec 2021 (COVID crash and recovery) | **+64.0%** | +51.1% | +62.7% | +47.2% | −36.6% / −33.7% |
| Dec 2021 – Dec 2022 (bear market) | **−0.6%** | −3.8% | −16.9% | −16.9% | −18.0% / −24.5% |
| Jan 2023 – Dec 2024 (big-tech rally) | +12.3% | +11.0% | **+56.8%** | +41.7% | −17.2% / −10.0% |
| Jan 2025 – Dec 2026 | **+49.1%** | +27.6% | +21.7% | +26.9% | −11.4% / −18.8% |
| **Full: Aug 2019 – Dec 2026 (7.4 years)** | **+181.7%** | +112.8% | +162.5% | +123.3% | −36.6% / −33.7% |

Over the full period that is 15.1% a year for the bot, 14.0% for the S&P 500 and 11.5% for VWCE. In euros the totals are +189.6%, +169.8% and +129.5%: the dollar fell against the euro. Volatility was similar for all three, at 16–19% a year.

Calendar-year returns in USD (current rules, one continuous run):

| Year | Bot | S&P 500 | VWCE |
| --- | --- | --- | --- |
| 2019 (from 1 Aug) | **+11.6%** | +9.2% | +8.6% |
| 2020 | +13.8% | **+18.3%** | +15.7% |
| 2021 | **+34.6%** | +28.7% | +18.4% |
| 2022 | **−2.2%** | −18.2% | −18.6% |
| 2023 | +8.1% | **+26.2%** | +22.7% |
| 2024 | +4.6% | **+24.9%** | +17.0% |
| 2025 | +16.1% | +17.7% | **+23.2%** |
| 2026 (to 10 Dec) | **+28.4%** | +4.0% | +4.2% |

The bot's worst drop came in the March 2020 crash, when it fell slightly more than the market. In 2022 it held up because rising interest rates hit expensive stocks hardest, and it owned cheap ones.

## Rule experiments

Two changes made the bot better in almost every year and were adopted, along with a third, equal weights, that was about neutral on returns. Two others were rejected. Each variant ran over the same 7.4 years (1 Aug 2019 – 10 Dec 2026, $100,000 start).

| Variant | End value | Return | Trades | Decision |
| --- | --- | --- | --- | --- |
| Old rules: no slack, falls sold at −40%, money split by discount | $212,829 | +112.8% | 1,111 | Replaced |
| Churn fix: owned stocks get slack on the safety checks | $238,919 | +138.9% | 774 | **Adopted** |
| + a price fall alone never sells an owned stock | $278,390 | +178.4% | 725 | **Adopted** |
| + the same money in each pick (current rules) | $281,696 | +181.7% | 648 | **Adopted** |
| Churn fix + sell after 2 years if 20 points behind the S&P | $207,926 | +107.9% | 769 | Rejected |
| + also buy stocks that fell 40% or more | $305,635 | +205.6% | 828 | Rejected |

Why each decision:

- **Slack for owned stocks:** in the 2021–26 test the old rules sold and bought back 40 positions within 10 days, as stocks flickered across a safety limit. With slack there were none.
- **No selling on a fall:** it was better or equal in every calendar year. The biggest gain came in the March 2020 crash (+14.7% vs +6.6% for 2020), a period that was not used to find the idea. Selling after big falls meant selling near the bottom.
- **Equal weights:** returns were about the same (+182% vs +178%), with a slightly smaller worst drop (−36.6% vs −37.7%) and 77 fewer trades. The size of the discount did not predict returns (see below), so sizing by it only put more money on the noisiest estimates. Switch back with `WEIGHTING = "discount"` in `trader/trade.py`.
- **Time limit for laggards:** worse in most years. Stocks that lagged for two years often recovered after being sold.
- **Buying falling stocks:** the best result on paper, but the stock list was chosen in 2026, so companies that crashed and never recovered are missing from it. That bias flatters exactly this variant, so it is not trustworthy.

A 50% resize band (instead of 25%) was also tested over 2021–26 and did worse (+41.7% vs +48.0%).

## How the bot's stocks did

Over the full 7.4 years, 80% of the positions the bot closed made money, but only 47% beat the S&P 500 over the same days. A typical position was held for 316 days, and the bot held about 15 stocks at a time. Profit and loss below is in dollars on a $100,000 start, current rules.

| Period | Best stocks | Worst stocks | What drove it |
| --- | --- | --- | --- |
| Aug 2019 – Dec 2021 | F +$7.7k, HPQ +$5.9k, ELV +$5.0k, NUE +$4.4k, MU +$4.1k | BBY −$3.4k, VZ −$0.7k | Technology and health insurers; 97% of closed positions made money |
| 2022 | CI +$2.4k, TRV +$1.5k, ALL +$1.1k, MET +$1.0k | F −$2.6k, COF −$2.0k, BBY −$1.6k, WHR −$1.3k, INTC −$1.2k | Insurers rose while cyclicals (cars, retail, appliances) fell |
| 2023 – 2024 | MO +$3.3k, COF +$2.6k, BMY +$2.1k, HPQ +$2.0k | NUE −$3.2k, PFE −$2.2k, CNC −$1.1k, CVS −$1.0k | No big-tech stocks; only 26% of closed positions beat the S&P |
| 2025 – 2026 | VLO +$7.5k, CRM +$5.9k, BBY +$5.6k, NUE +$4.8k, ACN +$4.6k | ADBE −$4.3k, CNC −$4.2k, CAG −$1.8k | Refiners and tech sold at fair value; 68% beat the S&P |
| **Full 7.4 years** | HPQ +$14.4k, VLO +$12.9k, F +$12.4k, NUE +$10.8k, BIIB +$10.2k | CNC −$9.0k, ADBE −$8.1k, CAG −$3.7k, PFE −$3.4k, CVS −$2.4k | Every sector made money overall; technology made the most (+$44.6k) |

Health insurers and pharma (CNC, PFE, CVS) were the most frequent big losers: cheap on past cash flows just before their profits fell. Under the old rules the same names lost more, because the bot sold and re-bought them repeatedly: in 2025–26 healthcare lost $11.2k under the old rules and made $1.8k under the current ones.

## Issues found and fixes made

Five issues were fixed; two findings about the screen's signal remain open.

| Issue | Effect | Fix |
| --- | --- | --- |
| Yahoo's `sharesOutstanding` counts one share class only | Fair value per share too high: GOOGL 2.1×, BRK-B +34%, META +15%, V +8%. BRK-B was a live pick on a fake 35% discount | Screener uses `impliedSharesOutstanding` (all classes), falling back to market cap ÷ price |
| Stocks that stopped trading kept their last price | AVB and EQR (delisted Aug 2026) were still scored at their August price and could be bought | Screener skips any stock with no trade for 7 days; AVB and EQR removed from the stock list |
| Stocks on a safety limit were sold and bought back | 40 round trips under 10 days in 2021–26; 63 re-buys within 30 days of a safety sale | Owned stocks are judged on looser limits (`HOLD_LIMITS`): F-score 4/9 instead of 5/9, debt and dilution slightly looser |
| A price fall sold owned stocks near the bottom | Stocks sold on a safety check beat the S&P by a median 22 points over the next 12 months (11 sales, 2021–26) | A fall alone never sells an owned stock; the 40% check still blocks new buys |
| A one-day Yahoo fetch error looked like "left the screen" | The bot would sell the whole position | Tickers the scan failed to fetch are held |

**Open findings:**

- **The discount did not predict returns.** Across all stocks and days in 2021–26, the discount's rank correlation with the next 12 months' return against the S&P was 0.003, essentially zero. The three fair-value methods for one stock differ by a median factor of 3, so a single fair value is fragile.
- **Picks lagged in the following year.** Stocks on the buy list trailed the S&P by a median 10 points over the next 12 months in 2021–26, mostly during the big-tech rally. Selling at fair value worked: sold stocks then trailed the S&P by a median 14 points.

## When the strategy works, and what kind of investing it is

The bot does best when markets fall or move sideways, and worst when a few expensive giants drive the market. It is not simply "good in bear markets, bad in bull markets":

- **Broad bull market (2019–21):** it kept up with the S&P 500 (+64% vs +63%) and beat VWCE (+47%), because most stocks rose, cheap ones included.
- **Narrow bull market (2023–24):** it fell far behind (+12% vs +57%). The gains came from a handful of large tech companies the screen never rates as cheap, so the bot never owned them.
- **Bear markets:** it is not automatically protective. 2022 suited it because rising interest rates hit expensive stocks hardest. In the sudden March 2020 crash it fell as much as the market (−37% vs −34%).
- **Against VWCE:** it beat VWCE in three of the four periods and by about 60 points over the full 7.4 years. VWCE itself trailed the S&P 500, because US stocks beat the rest of the world.

**This is value investing:** quantitative (rules-based) value investing, closer to Benjamin Graham than to Warren Buffett. It estimates what each business is worth from its cash flows (DCF), its current earnings with no growth (earnings power), and what similar companies trade at. It buys only at a 30% discount, Graham's margin of safety, and screens out value traps with the Piotroski F-score, a check designed for cheap stocks. It sells once the price is near fair value instead of holding great companies for decades, and it makes no judgment of moats or management. Similar systematic approaches include Joel Greenblatt's and Joseph Piotroski's.

Its path matches value investing's long history: it trails during long growth-led rallies and catches up when the market turns. Value stocks as a group lagged growth for most of 2010–2020, so long stretches where VWCE looks better should be expected. Held alongside VWCE, it is more likely to smooth the ride than to replace the index.

## Limits of this backtest

The results probably flatter the strategy. The main reasons, largest first:

1. **Survivorship bias:** the 165-stock list was chosen in 2026, so it leans towards companies that survived and stayed large. Companies that collapsed or were taken over before 2026 are missing (AVB and EQR were added back by hand).
2. **One period:** 7.4 years with about 15 stocks held at a time is a small sample. The rule changes were chosen on 2021–26 and checked on 2019–21; no data was held back beyond that.
3. **Annual figures only:** the backtest uses 10-K figures, which are up to a year old. The live screener also uses Yahoo's latest-quarter debt, cash and earnings, so on the same day about 95% of stocks get the same verdict, not all.
4. **Missing companies:** V and BRK-B report share counts only per share class, so they could not be valued and were left out.
5. **Missing debt:** for companies with finance arms (F, GM, DE, CAT), part of the debt is missing from the 10-K data, which makes them look cheaper. Leaving Ford out changed the 2021–26 result only slightly (+49.8% vs +48.0%).
6. **Costs and taxes:** fills are at the next open with a 0.05% cost; there are no taxes. In a taxable account, the bot's frequent trims and top-ups (about half of all money traded) would cost more.
7. **Small data quirks:** HON's share count is off for a few months in 2026 after its spin-off, and filer errors (MCD reported shares in millions) are corrected by rule.

## How to rerun it

From the repo root, one command per run (about 3 minutes for 5 years):

```bash
npm run backtest -- --start 2019-08-01 --end 2026-12-10                  # current rules
npm run backtest -- --start 2019-08-01 --end 2026-12-10 --rules old      # the bot before Dec 2026
npm run backtest -- --start 2019-08-01 --end 2026-12-10 \
    --set WEIGHTING='"discount"' --tag by-discount                       # try any bot setting
```

The key periods above are `--start 2019-08-01 --end 2021-12-09`, `--start 2021-12-10 --end 2022-12-30`, `--start 2023-01-03 --end 2024-12-31` and `--start 2025-01-02 --end 2026-12-10`. Options and the CSV files each run writes are listed in the [README](../README.md#backtest).
