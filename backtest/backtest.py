#!/usr/bin/env python3
"""
Bavni Pari backtest — replays the bot over a past period, every trading day.

Each day:
  1. Rebuild last night's scan as it would have looked then: the screener's own
     scoring on the 10-K figures SEC had published by that date, at that day's
     close price.
  2. Run the bot's own plan() against the simulated account, filled at the
     next day's open: sells first, then buys with cash above the 5% buffer.
Dividends are paid into cash on the ex-date. A stock that stops trading
(merger, delisting) is sold at its last price.

Benchmarks: the same money in SPY (S&P 500, dividends reinvested) at the same
open, and in VWCE (all-world, accumulating, Xetra, in EUR) at that day's close,
converted at EUR/USD.

Usage (from the repo root)
  npm run backtest -- --start 2021-12-10 --end 2026-12-10
  .venv/bin/python backtest/backtest.py --start 2025-01-01 --end 2025-12-31 --rules old

Writes CSVs to backtest/results/<start>_<end>[_<rules>]/:
  summary.csv      bot vs S&P 500 vs VWCE: returns (USD and EUR), yearly, risk
  daily.csv        every day: the three values, cash, positions, picks
  trades.csv       every order with the scan's discount, fair values and checks behind it
  round_trips.csv  each position from first buy to final sell, against SPY over the same days
  scans.csv        every stock, every day: price, fair value, discount, tier, failed checks

Limits: the stock list is today's (survivorship bias); fundamentals are annual 10-K
figures (the live screener also uses Yahoo's trailing-12-month numbers); fills
at the open with a small cost, no taxes.
"""
import argparse
import csv
import datetime as dt
import math
import os
import statistics
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "screener"))
sys.path.insert(0, os.path.join(ROOT, "trader"))
sys.path.insert(0, HERE)
import undervalued_stocks as us  # noqa: E402
import trade  # noqa: E402
import data  # noqa: E402

trade.load_env()
data.SEC_UA = os.environ.get("SEC_USER_AGENT", data.SEC_UA)


# ── Args ─────────────────────────────────────────────────────────────────────

def parse_args():
    ap = argparse.ArgumentParser(description="Replay the bavni-pari bot over a past period")
    ap.add_argument("--start", required=True, help="first trading day, YYYY-MM-DD")
    ap.add_argument("--end", default=dt.date.today().isoformat(), help="last day, YYYY-MM-DD (default today)")
    ap.add_argument("--cash", type=float, default=trade.SIM_EQUITY, help="starting money in USD")
    ap.add_argument("--cost", type=float, default=0.0005, help="cost per trade as a fraction of value (spread)")
    ap.add_argument("--rules", choices=["new", "old"], default="new",
                    help="old: the bot before Dec 2026 — owned stocks sold on the buy limits "
                         "(no slack, falls included) and money split by discount")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="override a bot setting from trader/trade.py, value as JSON, e.g. "
                         "--set WEIGHTING='\"discount\"' --set HOLD_LIMITS.min_return_12m=-0.5; "
                         "screener.NAME for a screener setting, e.g. screener.MIN_RETURN_12M=-1")
    ap.add_argument("--tag", help="suffix for the output folder name")
    ap.add_argument("--out", help="output folder (default backtest/results/<start>_<end>[_<tag>])")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    a.start, a.end = pd.Timestamp(a.start), pd.Timestamp(a.end)
    if a.end <= a.start:
        ap.error("--end must be after --start")
    tag = "_".join(x for x in ([] if a.rules == "new" else [a.rules]) + ([a.tag] if a.tag else []))
    a.out = a.out or os.path.join(HERE, "results", f"{a.start.date()}_{a.end.date()}" + (f"_{tag}" if tag else ""))
    return a


# ── Price lookups (fast, by position) ────────────────────────────────────────

class Px:
    def __init__(self, hist):
        h = hist.dropna(subset=["Close"])
        h = h[h["Close"] > 0]
        self.dates = h.index.values.astype("datetime64[D]")
        self.close = h["Close"].to_numpy(float)
        self.open = h["Open"].fillna(h["Close"]).to_numpy(float).copy()
        self.open[self.open <= 0] = self.close[self.open <= 0]
        self.adj = h["Adj Close"].to_numpy(float)
        self.div_cum = np.cumsum(h["Dividends"].fillna(0).to_numpy(float))
        self.divs = dict(zip(h.index[h["Dividends"] > 0], h["Dividends"][h["Dividends"] > 0]))
        sp = hist["Stock Splits"]
        self.all_splits = [(d, float(f)) for d, f in sp[sp > 0].items()]
        self.first = h.index[0] if len(h) else None
        self.last = h.index[-1] if len(h) else None

    def idx(self, day):
        """Index of the last bar on or before day, or -1."""
        return int(np.searchsorted(self.dates, np.datetime64(day.date()), side="right")) - 1

    def at(self, day, col="close"):
        i = self.idx(day)
        return float(getattr(self, col)[i]) if i >= 0 else None

    def on(self, day):
        """Bar exactly on day?"""
        i = self.idx(day)
        return i >= 0 and self.dates[i] == np.datetime64(day.date())

    def raw_factor(self, day):
        """Yahoo prices are adjusted for later splits; multiply to get the price as quoted that day."""
        f = 1.0
        for d, k in self.all_splits:
            if d > day:
                f *= k
        return f


# ── Load everything ──────────────────────────────────────────────────────────

def load(args):
    syms = [s for s in us.TICKER_UNIVERSE] + [s for s in data.EXTRA_CIKS if s not in us.TICKER_UNIVERSE]
    ciks = data.cik_map()
    P, S, INFO, missing = {}, {}, {}, []
    from concurrent.futures import ThreadPoolExecutor

    def get(sym):
        try:
            d = data.prices(sym)
            f = data.edgar_facts(sym, ciks[sym]) if sym in ciks else None
            return sym, d, f, None
        except Exception as e:
            return sym, None, None, str(e)

    print(f"  Loading prices (Yahoo) and 10-K data (SEC EDGAR) for {len(syms)} companies…", flush=True)
    with ThreadPoolExecutor(4) as ex:
        for sym, d, f, err in ex.map(get, syms):
            if err or d is None or f is None or len(d["hist"]) == 0:
                missing.append(f"{sym} ({err or 'no data'})")
                continue
            P[sym] = Px(d["hist"])
            S[sym] = data.Statements(f, data.real_splits(d["hist"]), bank=sym in data.NO_EBIT)
            INFO[sym] = d["info"]
    bench = {k: Px(data.prices(k)["hist"]) for k in ("SPY", "VWCE.DE", "EURUSD=X")}
    if missing:
        print("  No data for: " + ", ".join(missing))
    return P, S, INFO, bench


# ── The scan, as of one day ──────────────────────────────────────────────────

def market_row(sym, day, px, st, info):
    """fetch_market()'s fields, rebuilt from that day's price and the published 10-Ks."""
    inc, bal, cf, meta = st
    i = px.idx(day)
    if i < 0 or (day - pd.Timestamp(px.dates[i])).days > 7:      # not trading (yet / any more)
        return None, None
    price = px.close[i] * px.raw_factor(day)                       # as quoted that day
    g = lambda *n: us.stmt_at(bal, 0, *n)
    shares = g("Ordinary Shares Number")
    if not shares:
        return None, None
    if sym == "BRK-B":
        shares *= 1500                                              # reported in Class A equivalents
    ni, eq = g("Net Income"), g("Stockholders Equity")
    debt, cash = g("Total Debt") or 0.0, g("Cash Cash Equivalents And Short Term Investments") or 0.0
    dp = g("Cash Dividends Paid")
    eps = ni / shares if ni is not None else None
    book = eq / shares if eq else None
    mc = price * shares
    # trailing 12 months of dividends and price return
    j = int(np.searchsorted(px.dates, np.datetime64((day - pd.Timedelta(days=365)).date())))
    divs = (px.div_cum[i] - (px.div_cum[j - 1] if j > 0 else 0.0)) * px.raw_factor(day)
    r12 = mom = None
    if i - j >= 230:
        r12 = float(px.adj[i] / px.adj[j] - 1)
        mom = float(px.adj[i - 21] / px.adj[j] - 1)
    ft = info.get("firstTradeDateMilliseconds")
    listed = (day - pd.Timestamp(ft, unit="ms")).days / 365.25 if ft else None   # unknown: passes
    return {
        "name": info.get("shortName"), "sector": info.get("sector") or "Unknown",
        "industry": info.get("industry") or "",
        "price": price, "market_cap": mc, "ev": mc + debt - cash,
        "ebitda_ttm": g("EBITDA"), "total_debt": debt, "total_cash": cash, "shares": shares,
        "pe": price / eps if eps and eps > 0 else None,
        "pb": price / book if book and book > 0 else None,
        "eps": eps, "book_ps": book,
        "roe": ni / eq if ni is not None and eq and eq > 0 else None,
        "payout_ratio": abs(dp) / ni if dp is not None and ni and ni > 0 else None,
        "div_yield": divs / price if price else 0.0,
        "listed_years": listed, "momentum": mom, "return_12m": r12,
    }, meta


_MKT = {}
us.yf = SimpleNamespace(Ticker=lambda s: s)        # the screener never touches Yahoo here
us.fetch_market = lambda sym: _MKT[sym]


def build_scan(day, P, S, INFO):
    rows, meta = [], {}
    _MKT.clear()
    for sym in P:
        st = S[sym].asof(day)
        if st is None:
            continue
        m, mt = market_row(sym, day, P[sym], st, INFO[sym])
        if m is None:
            continue
        _MKT[sym] = m
        f = us.fetch_fundamentals(SimpleNamespace(financials=st[0], balance_sheet=st[1], cashflow=st[2]))
        row, _ = us.analyse_ticker(sym, f)
        if row:
            rows.append(row)
            meta[sym] = mt
    if not rows:
        return {"results": [], "skipped": []}, meta
    df = us.score(pd.DataFrame(rows))
    return {"results": us.to_output_rows(df), "skipped": []}, meta


# ── Simulation ───────────────────────────────────────────────────────────────

CHECK_CODE = {"profitable": "unprofitable", "fscore": "fscore", "debt": "debt",
              "dilution": "dilution", "falling": "falling"}


def fv_by_method(r):
    return {x["method"]: x["value"] for x in r.get("fair_values") or []}


def run(args, P, S, INFO, B):
    spy = B["SPY"]
    cal = pd.DatetimeIndex(spy.dates[(spy.dates >= np.datetime64(args.start.date()))
                                     & (spy.dates <= np.datetime64(args.end.date()))])
    if len(cal) < 2:
        sys.exit("No trading days in that range.")
    prev_all = spy.dates[spy.dates < np.datetime64(cal[0].date())]
    prev = pd.Timestamp(prev_all[-1])

    cash, pos, basis = args.cash, {}, {}            # pos: sym → shares (today's split units)
    open_trip = {}                                  # sym → round-trip record
    trips, trades, daily, scans_out = [], [], [], []
    div_total = cost_total = 0.0
    last_safe_sell = {}

    for n, day in enumerate(cal):
        # dividends (ex-date today) and delistings
        for s in list(pos):
            px = P[s]
            if day in px.divs:
                amt = pos[s] * float(px.divs[day])
                cash += amt
                div_total += amt
                if s in open_trip:
                    open_trip[s]["dividends"] += amt
        for s in list(pos):
            px = P[s]
            if px.last < day - pd.Timedelta(days=7):            # stopped trading: sold at the last price
                p = float(px.close[-1])
                cash += pos[s] * p
                trades.append(dict(date=day.date(), symbol=s, name=INFO[s].get("shortName"),
                                   sector=INFO[s].get("sector"), side="sell", reason="delisted",
                                   shares=pos[s], price=p, value=pos[s] * p,
                                   realized_pnl=round(pos[s] * (p - basis[s]), 2),
                                   realized_pnl_pct=round((p / basis[s] - 1) * 100, 2),
                                   held_days=(day - open_trip[s]["entry"]).days if s in open_trip else None))
                close_trip(s, open_trip, trips, day, pos[s] * p, "delisted", None, B)
                del pos[s]

        scan, meta = build_scan(prev, P, S, INFO)
        by = {r["symbol"]: r for r in scan["results"]}
        opens = {s: P[s].at(day, "open") if P[s].on(day) else P[s].at(day, "close")
                 for s in set(pos) | set(by)}
        holdings = {s: {"qty": q, "value": q * opens[s], "price": opens[s]} for s, q in pos.items()}
        equity = cash + sum(h["value"] for h in holdings.values())
        actions, weights = trade.plan(scan, equity, holdings)

        def record(a, s, q, p, value, pnl=None, pnl_pct=None, held=None):
            r = by.get(s, {})
            fv = fv_by_method(r)
            mt = meta.get(s, {})
            failed = [CHECK_CODE[c["check"]] for c in r.get("checks", []) if not c.get("ok")]
            trades.append(dict(
                date=day.date(), symbol=s, name=r.get("name") or INFO[s].get("shortName"),
                sector=r.get("sector") or INFO[s].get("sector"), side=a["side"], reason=a["reason"],
                shares=q, price=p, price_quoted=p * P[s].raw_factor(day), value=value,
                target_weight_pct=round(weights.get(s, 0) * 100, 2) if s in weights else None,
                equity_before=equity,
                discount_pct=r.get("margin_of_safety"), fair_value=r.get("fair_value"),
                scan_price=r.get("price"), upside_pct=r.get("upside_pct"),
                fv_dcf=fv.get("DCF"), fv_earnings_power=fv.get("Earnings power"),
                fv_sector_multiple=fv.get("Sector multiple"),
                fv_justified_pb=fv.get("Justified P/B"), fv_sector_pe=fv.get("Sector P/E"),
                methods_agree=r.get("methods_agree"), methods_total=r.get("methods_total"),
                tier=r.get("tier"), safe=r.get("safe"), still_safe=trade.still_safe(r) if r else None,
                failed_checks=";".join(failed),
                return_12m_pct=r.get("return_12m_pct"), fscore=r.get("fscore"), fscore_max=r.get("fscore_max"),
                interest_coverage=r.get("interest_coverage"), net_debt_ebitda=r.get("net_debt_ebitda"),
                buyback_yield_pct=r.get("buyback_yield_pct"), pe=r.get("pe"), grade=r.get("grade"),
                fcf_growth_pct=r.get("fcf_growth_pct"),
                statements_fy_end=mt.get("fy_end").date() if mt.get("fy_end") is not None else None,
                statements_filed=mt.get("filed").date() if mt.get("filed") is not None else None,
                realized_pnl=pnl, realized_pnl_pct=pnl_pct, held_days=held))

        # sells first
        for a in [a for a in actions if a["side"] == "sell"]:
            s, p = a["symbol"], opens[a["symbol"]]
            q = pos[s] if a["all"] else min(pos[s], a["value"] / p)
            proceeds = q * p * (1 - args.cost)
            cost_total += q * p * args.cost
            cash += proceeds
            pnl = proceeds - q * basis[s]
            held = (day - open_trip[s]["entry"]).days if s in open_trip else None
            record(a, s, q, p, q * p, round(pnl, 2), round((p * (1 - args.cost) / basis[s] - 1) * 100, 2), held)
            pos[s] -= q
            if s in open_trip:
                open_trip[s]["proceeds"] += proceeds
                open_trip[s]["n_sells"] += 1
            if pos[s] <= 1e-9 or a["all"]:
                del pos[s]
                close_trip(s, open_trip, trips, day, 0.0, a["reason"], by.get(s, {}).get("margin_of_safety"), B)
                if a["reason"] == "safety":
                    last_safe_sell[s] = day
        # then buys, capped at cash above the buffer
        eq_now = cash + sum(q * opens[s] for s, q in pos.items())
        spend = max(0.0, cash - trade.CASH_BUFFER * eq_now)
        buys = [a for a in actions if a["side"] == "buy"]
        want = sum(a["value"] for a in buys)
        scale = min(1.0, spend / want) if want else 1.0
        for a in buys:
            amt = a["value"] * scale
            if amt < trade.MIN_ORDER:
                continue
            s, p = a["symbol"], opens[a["symbol"]]
            q = amt * (1 - args.cost) / p
            cost_total += amt * args.cost
            cash -= amt
            old = pos.get(s, 0.0)
            basis[s] = (old * basis.get(s, 0.0) + amt) / (old + q)
            pos[s] = old + q
            if s not in open_trip:
                r = by.get(s, {})
                open_trip[s] = dict(symbol=s, sector=r.get("sector"), entry=day, invested=0.0, proceeds=0.0,
                                    dividends=0.0, n_buys=0, n_sells=0,
                                    entry_discount_pct=r.get("margin_of_safety"),
                                    rebought_within_30d=bool(s in last_safe_sell and
                                                             (day - last_safe_sell[s]).days <= 30))
            open_trip[s]["invested"] += amt
            open_trip[s]["n_buys"] += 1
            record(a, s, q, p, amt)

        # end of day
        value = {s: q * P[s].at(day) for s, q in pos.items()}
        eq_close = cash + sum(value.values())
        picks = [r["symbol"] for r in scan["results"] if r["tier"] == 0]
        daily.append(dict(date=day, bot=eq_close, cash=cash, invested_pct=round(100 * (1 - cash / eq_close), 2),
                          positions=len(pos), picks=len(picks), pick_list=" ".join(picks),
                          holdings=" ".join(f"{s}:{100 * v / eq_close:.1f}%" for s, v in
                                            sorted(value.items(), key=lambda kv: -kv[1]))))
        for r in scan["results"]:
            fv = fv_by_method(r)
            scans_out.append(dict(
                date=day.date(), symbol=r["symbol"], sector=r["sector"], price=r["price"],
                fair_value=r["fair_value"], discount_pct=r["margin_of_safety"], tier=r["tier"],
                safe=r["safe"], still_safe=trade.still_safe(r),
                failed_checks=";".join(CHECK_CODE[c["check"]] for c in r["checks"] if not c["ok"]),
                fv_dcf=fv.get("DCF"), fv_earnings_power=fv.get("Earnings power"),
                fv_sector_multiple=fv.get("Sector multiple"),
                return_12m_pct=r["return_12m_pct"], fscore=r["fscore"], held=r["symbol"] in pos,
                weight_pct=round(100 * value.get(r["symbol"], 0) / eq_close, 2)))
        prev = day
        if not args.quiet and (n % 21 == 0 or n == len(cal) - 1):
            print(f"  {day.date()}  ${eq_close:>12,.0f}  {len(pos):>2} stocks  {len(picks):>2} picks  "
                  f"{len(trades):>5} trades so far", flush=True)

    last = cal[-1]
    for s in list(open_trip):
        close_trip(s, open_trip, trips, last, pos[s] * P[s].at(last), "still held",
                   None, B, still_open=True)
    return dict(daily=daily, trades=trades, trips=trips, scans=scans_out, dividends=div_total,
                costs=cost_total, cal=cal)


def close_trip(s, open_trip, trips, day, extra_value, reason, exit_discount, B, still_open=False):
    t = open_trip.pop(s, None)
    if t is None:
        return
    spy = B["SPY"]
    t = dict(t)
    end_value = t["proceeds"] + extra_value + t["dividends"]
    t.update(exit=day, days_held=(day - t["entry"]).days, exit_reason=reason,
             exit_discount_pct=exit_discount, still_open=still_open,
             pnl=end_value - t["invested"],
             return_pct=(end_value / t["invested"] - 1) * 100 if t["invested"] else None,
             spy_return_pct=(spy.at(day, "adj") / spy.at(t["entry"], "adj") - 1) * 100)
    t["excess_vs_spy_pct"] = t["return_pct"] - t["spy_return_pct"] if t["return_pct"] is not None else None
    t["entry"], t["exit"] = t["entry"].date(), t["exit"].date()
    trips.append(t)


# ── Benchmarks and summary ───────────────────────────────────────────────────

def benchmark_curves(res, args, B):
    cal = res["cal"]
    spy, vw, fx = B["SPY"], B["VWCE.DE"], B["EURUSD=X"]
    d0 = cal[0]
    spy0 = spy.at(d0, "open") * spy.at(d0, "adj") / spy.at(d0, "close")     # bought at the open, divs reinvested
    vw0, fx0 = vw.at(d0), fx.at(d0)
    if vw0 is None:
        sys.exit("VWCE has no prices before 2019-07: pick a later --start.")
    rows = []
    for d in res["daily"]:
        day, fxd = d["date"], fx.at(d["date"])
        spy_usd = args.cash * spy.at(day, "adj") / spy0
        vw_usd = args.cash * (vw.at(day) / vw0) * (fxd / fx0)
        rows.append({**d, "date": day.date(), "bot": round(d["bot"], 2), "cash": round(d["cash"], 2),
                     "sp500": round(spy_usd, 2), "vwce": round(vw_usd, 2), "eurusd": round(fxd, 5),
                     "bot_eur": round(d["bot"] / fxd, 2), "sp500_eur": round(spy_usd / fxd, 2),
                     "vwce_eur": round(vw_usd / fxd, 2)})
    return pd.DataFrame(rows)


def stats(series, years):
    s = series.astype(float)
    r = s.pct_change().dropna()
    total = s.iloc[-1] / s.iloc[0] - 1
    vol = r.std() * math.sqrt(252)
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 else total
    dd = (s / s.cummax() - 1).min()
    down = r[r < 0].std() * math.sqrt(252)
    return {"total_return_pct": total * 100, "cagr_pct": cagr * 100, "volatility_pct": vol * 100,
            "max_drawdown_pct": dd * 100, "sharpe_rf0": (r.mean() * 252) / vol if vol else None,
            "sortino_rf0": (r.mean() * 252) / down if down else None,
            "best_day_pct": r.max() * 100, "worst_day_pct": r.min() * 100}


def summary(df, res, args):
    years = (pd.Timestamp(df["date"].iloc[-1]) - pd.Timestamp(df["date"].iloc[0])).days / 365.25
    out = []
    first = df.iloc[0]
    base = {"bot": args.cash, "sp500": args.cash, "vwce": args.cash}
    # value before day 1's moves: the starting money
    for cur, suffix in (("USD", ""), ("EUR", "_eur")):
        for k in ("bot", "sp500", "vwce"):
            s = pd.concat([pd.Series([base[k] / (1 if cur == "USD" else first["eurusd"])]), df[k + suffix]],
                          ignore_index=True)
            st = stats(s, years)
            for m, v in st.items():
                out.append({"metric": f"{m} ({cur})", "series": k, "value": None if v is None else round(v, 2)})
            out.append({"metric": f"end_value ({cur})", "series": k, "value": round(float(s.iloc[-1]), 2)})
    d = df.copy()
    d["year"] = pd.to_datetime(d["date"]).dt.year
    for y, g in d.groupby("year"):
        prev = d[d["year"] < y]
        for k in ("bot", "sp500", "vwce"):
            for cur, suffix in (("USD", ""), ("EUR", "_eur")):
                start = prev[k + suffix].iloc[-1] if len(prev) else (args.cash if cur == "USD" else args.cash / first["eurusd"])
                out.append({"metric": f"return {y}{' (part)' if len(g) < 240 else ''} ({cur})", "series": k,
                            "value": round((g[k + suffix].iloc[-1] / start - 1) * 100, 2)})
    T, R = res["trades"], [t for t in res["trips"]]
    closed = [t for t in R if not t["still_open"]]
    bot = lambda m, v: out.append({"metric": m, "series": "bot", "value": v})
    bot("trades", len(T))
    for reason in ("new", "add", "trim", "fair", "safety", "gone", "delisted"):
        bot(f"trades: {reason}", sum(1 for t in T if t["reason"] == reason))
    bought = sum(t["value"] for t in T if t["side"] == "buy")
    bot("turnover_per_year (buys / avg equity)", round(bought / df["bot"].mean() / max(years, 1e-9), 2))
    bot("dividends_received", round(res["dividends"], 2))
    bot("trading_costs", round(res["costs"], 2))
    bot("avg_cash_pct", round(100 - df["invested_pct"].mean(), 2))
    bot("avg_positions", round(df["positions"].mean(), 2))
    bot("avg_picks", round(df["picks"].mean(), 2))
    bot("round_trips_closed", len(closed))
    if closed:
        bot("win_rate_pct (closed trips)", round(100 * sum(t["pnl"] > 0 for t in closed) / len(closed), 1))
        bot("beat_spy_rate_pct (closed trips)", round(100 * sum(t["excess_vs_spy_pct"] > 0 for t in closed) / len(closed), 1))
        bot("median_days_held (closed)", statistics.median(t["days_held"] for t in closed))
        bot("median_return_pct (closed)", round(statistics.median(t["return_pct"] for t in closed), 2))
        bot("round_trips_under_10_days", sum(1 for t in closed if t["days_held"] < 10))
        bot("rebought_within_30d_of_safety_sale", sum(1 for t in R if t["rebought_within_30d"]))
    return pd.DataFrame(out), years


def write_csv(path, rows):
    rows = list(rows)
    if not rows:
        open(path, "w").close()
        return
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items()})


def apply_settings(pairs):
    """--set NAME=VALUE overrides of trade.py (or screener.NAME) settings."""
    import json
    for pair in pairs:
        name, _, raw = pair.partition("=")
        value = json.loads(raw)
        mod = us if name.startswith("screener.") else trade
        name = name.removeprefix("screener.")
        if "." in name:
            d, key = name.split(".", 1)
            if key not in getattr(mod, d):
                sys.exit(f"--set: no {d}.{key}")
            getattr(mod, d)[key] = value
        else:
            if not hasattr(mod, name):
                sys.exit(f"--set: no setting {name}")
            setattr(mod, name, value)
        print(f"  setting {pair}")


def main():
    args = parse_args()
    apply_settings(args.set)
    if args.rules == "old":
        trade.still_safe = lambda r: bool(r.get("safe"))
        trade.WEIGHTING = "discount"
    P, S, INFO, B = load(args)
    print(f"  Replaying {args.start.date()} → {args.end.date()}, ${args.cash:,.0f}, rules: {args.rules}")
    res = run(args, P, S, INFO, B)
    df = benchmark_curves(res, args, B)
    summ, years = summary(df, res, args)

    os.makedirs(args.out, exist_ok=True)
    summ.pivot_table(index="metric", columns="series", values="value", sort=False).reset_index() \
        .to_csv(os.path.join(args.out, "summary.csv"), index=False)
    cols = ["date", "bot", "sp500", "vwce", "bot_eur", "sp500_eur", "vwce_eur", "eurusd", "cash",
            "invested_pct", "positions", "picks", "pick_list", "holdings"]
    df[cols].to_csv(os.path.join(args.out, "daily.csv"), index=False)
    write_csv(os.path.join(args.out, "trades.csv"), res["trades"])
    write_csv(os.path.join(args.out, "round_trips.csv"), res["trips"])
    write_csv(os.path.join(args.out, "scans.csv"), res["scans"])

    g = lambda m, k: summ[(summ.metric == m) & (summ.series == k)]["value"].iloc[0]
    print(f"\n  {args.start.date()} → {args.end.date()}  ({years:.1f} years, ${args.cash:,.0f} start)\n")
    print(f"  {'':10}{'end value':>12}{'USD':>9}{'EUR':>9}{'a year':>9}{'max drop':>10}")
    for k, name in (("bot", "Bot"), ("sp500", "S&P 500"), ("vwce", "VWCE")):
        print(f"  {name:10}{g('end_value (USD)', k):>12,.0f}{g('total_return_pct (USD)', k):>8.1f}%"
              f"{g('total_return_pct (EUR)', k):>8.1f}%{g('cagr_pct (USD)', k):>8.1f}%{g('max_drawdown_pct (USD)', k):>9.1f}%")
    print(f"\n  {len(res['trades'])} trades, dividends ${res['dividends']:,.0f}, costs ${res['costs']:,.0f}")
    print(f"  CSVs → {os.path.relpath(args.out, os.getcwd())}/")


if __name__ == "__main__":
    main()
