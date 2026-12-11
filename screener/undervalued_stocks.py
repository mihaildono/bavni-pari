#!/usr/bin/env python3
"""
Undervalued US Stock Screener (model v3 — value investing)
==========================================================
Goal: find companies trading well below what they are worth, without
buying value traps. Dividends are not required.

1. Universe filter
     Market cap ≥ $1B, listed ≥ 10 years.

2. Fair value per share — three independent estimates, take the median
     Operating companies:
       - DCF               3y avg FCF grown at its own (capped) rate, 5y + terminal, minus net debt
       - Earnings power    3y avg after-tax EBIT ÷ WACC, minus net debt (no growth: the floor)
       - Sector multiple   sector median EV/EBIT × 3y avg EBIT, minus net debt
     Banks / insurers (no EBIT):
       - Justified P/B     book × (ROE − g) ÷ (cost of equity − g)
       - Sector P/E        median P/E of financials × EPS
   Margin of safety = (fair value − price) ÷ fair value.

3. Valuation label
     Undervalued   MoS ≥ 30% and at least 2 methods value it above the price
     Fair          0 ≤ MoS < 30% (or methods disagree)
     Overvalued    MoS < 0

4. Safety checks (all must pass, else the stock is flagged "risky")
     - Positive 3-year average earnings and free cash flow
     - Piotroski F-score ≥ 5/9
     - Interest cover ≥ 3× or net debt ≤ 3× EBITDA (6×/2× for utilities and REITs)
     - Net share issuance under 2% a year
     - Price not down more than 40% over 12 months (falling knife)

5. Ranking
     Undervalued & safe first, then undervalued but risky, then the rest;
     each group sorted by margin of safety.
   A 0–100 business grade (quality + shareholder return percentiles) is
   shown alongside as supporting evidence.

Runs (from the repo root):
  Full scan (statements + prices, slow — weekly):
    python3 screener/undervalued_stocks.py --output site/data/weekly.json
  Quick price refresh (reuses fundamentals from the last full scan — daily):
    python3 screener/undervalued_stocks.py --quick --output site/data/daily.json
  If fewer than --min-coverage of the tickers return data (e.g. Yahoo is
  rate-limiting), the script exits with code 2 and writes nothing.
"""

import argparse
import datetime
import json
import math
import os
import statistics
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor

warnings.filterwarnings("ignore")

try:
    import yfinance as yf
    import pandas as pd
    import numpy as np
    from tabulate import tabulate
except ImportError as e:
    sys.exit(f"Missing dependency: {e}. Run: pip3 install yfinance pandas numpy tabulate")

MODEL_VERSION = 3

# ── Configuration ────────────────────────────────────────────────────────────

TICKER_UNIVERSE = [
    # Technology
    "AAPL","MSFT","GOOGL","META","INTC","CSCO","IBM","HPQ","TXN","QCOM","ORCL","ADBE","CRM","NVDA",
    "AMD","AVGO","MU","AMAT","LRCX","ACN","ADSK",
    # Financials
    "JPM","BAC","WFC","GS","MS","AXP","BRK-B","BLK","USB","PNC","TFC","COF","MRSH",
    "V","MA","SCHW","MET","PRU","AIG","ALL","TRV","CB","PYPL",
    # Healthcare
    "JNJ","PFE","MRK","ABT","MDT","UNH","CVS","HUM","CI","AMGN","BMY","LLY","ABBV","GILD",
    "REGN","VRTX","BIIB","ELV","CNC","MOH",
    # Consumer Staples
    "PG","KO","PEP","MO","PM","CL","GIS","HRL","SJM","CPB","CAG","CLX","CHD",
    # Consumer Discretionary
    "MCD","YUM","DPZ","SBUX","NKE","TGT","COST","LOW","HD","TJX","ROST","BBY","WHR",
    "AMZN","BKNG","AZO","ORLY","EBAY","GM","F",
    # Energy
    "XOM","CVX","COP","PSX","VLO","MPC","OKE","KMI","WMB","EOG","HAL","SLB",
    # Industrials
    "GE","HON","MMM","CAT","DE","EMR","ETN","ROK","PH","ITW","DOV","GWW","MSI","ROP",
    "CPRT","DAL","UAL",
    # Utilities
    "NEE","DUK","SO","AEP","EXC","XEL","ED","WEC","ES","ETR","PPL","FE","CNP",
    # Materials
    "LIN","APD","ECL","DD","PPG","SHW","NEM","FCX","NUE","VMC","MLM",
    # Real Estate
    "PLD","AMT","CCI","EQIX","O","SPG","PSA","VTR",   # AVB, EQR: delisted Aug 2026
    # Communication
    "VZ","T","CMCSA","DIS","NFLX","CHTR","TMUS","LUMN",
]

# Valuation
WACC = 0.09
TERMINAL_GROWTH = 0.025
FCF_GROWTH_YEARS = 5
FCF_GROWTH_MIN, FCF_GROWTH_MAX, FCF_GROWTH_DEFAULT = -0.05, 0.12, 0.03
COST_OF_EQUITY = 0.10     # banks / insurers
BANK_GROWTH = 0.03
ROE_CAP = 0.25            # don't let one great year make a bank look priceless
MOS_THRESHOLD = 0.30      # margin of safety needed to call a stock undervalued
MIN_METHODS_AGREE = 2

# Safety checks
MIN_FSCORE_RATIO = 5 / 9
MIN_INTEREST_COVER, MAX_NET_DEBT_EBITDA = 3.0, 3.0
HEAVY_DEBT_SECTORS = {"Utilities", "Real Estate"}       # debt-funded by design
MIN_INTEREST_COVER_HEAVY, MAX_NET_DEBT_EBITDA_HEAVY = 2.0, 6.0
MAX_DILUTION = -0.02          # net buyback yield floor (−2%/yr = issuing shares)
MIN_RETURN_12M = -0.40        # falling knife
EXPECTED_GROWTH_RANGE = (0.0, 0.08)

# Universe filter
MIN_MARKET_CAP = 1e9
MIN_LISTED_YEARS = 10
SECTOR_MIN_PEERS = 4   # below this, sector comparisons fall back to the whole universe
MAX_PRICE_AGE_DAYS = 7  # no trade for longer than this: skipped as delisted / suspended

# Supporting evidence: percentile metrics (used for cell tints) and the business grade
EVIDENCE = {
    "value":   ["earnings_yield", "fcf_yield", "dcf_margin", "pe_relative", "multiple_relative"],
    "quality": ["return_on_capital", "balance_sheet", "fscore"],
    "returns": ["shareholder_yield", "payout_safety"],
}
GRADE_WEIGHTS = {
    "return_on_capital": 0.10, "balance_sheet": 0.08, "fscore": 0.07,
    "shareholder_yield": 0.10, "payout_safety": 0.05,
}
FINANCIAL_NA = {"earnings_yield", "fcf_yield", "dcf_margin", "balance_sheet"}

# ── Helpers ──────────────────────────────────────────────────────────────────

def num(v):
    """Return a finite float or None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def stmt_series(df, *names):
    """Values for the first matching row, most recent year first, NaNs dropped."""
    if df is None or df.empty:
        return []
    for n in names:
        if n in df.index:
            return [x for x in (num(v) for v in df.loc[n].tolist()) if x is not None]
    return []


def stmt_at(df, col, *names):
    """Value at a column position (0 = latest year) for the first matching row."""
    if df is None or df.empty or col >= df.shape[1]:
        return None
    for n in names:
        if n in df.index:
            return num(df.loc[n].iloc[col])
    return None


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def clip(x, lo, hi):
    return max(lo, min(hi, x))


def isna(v):
    return v is None or (isinstance(v, float) and math.isnan(v))


def retry(fn, tries=3):
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 + 3 * i)


# ── Fundamentals (slow: three annual statements) ────────────────────────────

def piotroski(inc, bal, cf):
    """Return (passed, available) over the 9 Piotroski signals."""
    g = stmt_at
    ni0, ni1 = g(inc, 0, "Net Income"), g(inc, 1, "Net Income")
    ta0, ta1 = g(bal, 0, "Total Assets"), g(bal, 1, "Total Assets")
    ocf0 = g(cf, 0, "Operating Cash Flow")
    ltd0, ltd1 = g(bal, 0, "Long Term Debt"), g(bal, 1, "Long Term Debt")
    ca0, ca1 = g(bal, 0, "Current Assets"), g(bal, 1, "Current Assets")
    cl0, cl1 = g(bal, 0, "Current Liabilities"), g(bal, 1, "Current Liabilities")
    sh0, sh1 = g(bal, 0, "Ordinary Shares Number"), g(bal, 1, "Ordinary Shares Number")
    gp0, gp1 = g(inc, 0, "Gross Profit"), g(inc, 1, "Gross Profit")
    rv0, rv1 = g(inc, 0, "Total Revenue"), g(inc, 1, "Total Revenue")

    checks = []
    roa0 = ni0 / ta0 if ni0 is not None and ta0 else None
    roa1 = ni1 / ta1 if ni1 is not None and ta1 else None
    if roa0 is not None:
        checks.append(roa0 > 0)                                  # profitable
    if ocf0 is not None:
        checks.append(ocf0 > 0)                                  # cash generative
    if roa0 is not None and roa1 is not None:
        checks.append(roa0 > roa1)                               # ROA improving
    if ocf0 is not None and ni0 is not None:
        checks.append(ocf0 > ni0)                                # earnings backed by cash
    if ltd0 is not None and ltd1 is not None and ta0 and ta1:
        checks.append(ltd0 / ta0 <= ltd1 / ta1)                  # leverage not rising
    if ca0 and ca1 and cl0 and cl1:
        checks.append(ca0 / cl0 > ca1 / cl1)                     # liquidity improving
    if sh0 and sh1:
        checks.append(sh0 <= sh1 * 1.005)                        # no dilution
    if gp0 is not None and gp1 is not None and rv0 and rv1:
        checks.append(gp0 / rv0 > gp1 / rv1)                     # margin improving
    if rv0 and rv1 and ta0 and ta1:
        checks.append(rv0 / ta0 > rv1 / ta1)                     # asset turnover improving
    return sum(checks), len(checks)


def fetch_fundamentals(tk):
    inc, bal, cf = tk.financials, tk.balance_sheet, tk.cashflow

    ebit = stmt_at(inc, 0, "EBIT", "Operating Income")
    ebit_avg3 = mean(stmt_series(inc, "EBIT", "Operating Income")[:3])
    ni_avg3 = mean(stmt_series(inc, "Net Income")[:3])
    tax = stmt_at(inc, 0, "Tax Rate For Calcs")
    tax = min(max(tax, 0.0), 0.35) if tax is not None else 0.21
    interest = stmt_at(inc, 0, "Interest Expense", "Interest Expense Non Operating")
    invested = stmt_at(bal, 0, "Invested Capital")

    fcf_hist = stmt_series(cf, "Free Cash Flow")[:4]
    fcf_avg = mean(fcf_hist[:3])
    fcf_growth = FCF_GROWTH_DEFAULT
    if len(fcf_hist) >= 3 and fcf_hist[0] > 0 and fcf_hist[-1] > 0:
        cagr = (fcf_hist[0] / fcf_hist[-1]) ** (1 / (len(fcf_hist) - 1)) - 1
        fcf_growth = clip(cagr, FCF_GROWTH_MIN, FCF_GROWTH_MAX)

    divs_paid = mean([abs(x) for x in stmt_series(cf, "Cash Dividends Paid")[:3]])
    repurchase = stmt_series(cf, "Repurchase Of Capital Stock")[:3]
    issuance = stmt_series(cf, "Issuance Of Capital Stock")[:3]
    net_buyback = None
    if cf is not None and not cf.empty:
        net_buyback = (mean([-x for x in repurchase]) or 0.0) - (mean(issuance) or 0.0)

    passed, avail = piotroski(inc, bal, cf)

    return {
        "has_ebit": ebit is not None,
        "ebit": ebit,
        "ebit_avg3": ebit_avg3,
        "net_income_avg3": ni_avg3,
        "tax_rate": tax,
        "interest_expense": abs(interest) if interest is not None else None,
        "invested_capital": invested,
        "fcf_avg3": fcf_avg,
        "fcf_growth": fcf_growth,
        "dividends_paid_avg3": divs_paid or 0.0,
        "net_buyback_avg3": net_buyback,
        "fscore": passed,
        "fscore_max": avail,
    }


# ── Market data (fast: info + 13 months of prices) ──────────────────────────

def fetch_market(tk):
    info = tk.info or {}
    price = num(info.get("currentPrice")) or num(info.get("regularMarketPrice")) or num(info.get("previousClose"))

    momentum = return_12m = None
    hist = tk.history(period="13mo", auto_adjust=True)
    # Delisted or suspended: Yahoo keeps serving the last price (AVB, EQR after Aug 2026)
    traded = hist["Close"].dropna() if hist is not None and len(hist) else None
    last_trade = traded.index[-1].date() if traded is not None and len(traded) else None
    if hist is not None and len(hist) > 230:
        close = hist["Close"]
        start = close[close.index >= close.index[-1] - pd.Timedelta(days=365)].iloc[0]
        momentum = float(close.iloc[-22] / start - 1)   # 12-1 month: skip the last month
        return_12m = float(close.iloc[-1] / start - 1)

    first_trade = num(info.get("firstTradeDateMilliseconds"))
    listed_years = None
    if first_trade is not None:
        listed = datetime.datetime.fromtimestamp(first_trade / 1000, datetime.UTC)
        listed_years = (datetime.datetime.now(datetime.UTC) - listed).days / 365.25

    # yfinance's dividendYield is a percent in some builds and a decimal in others;
    # dividendRate / price is unambiguous.
    div_rate = num(info.get("dividendRate")) or 0.0
    return {
        "name": info.get("shortName") or info.get("longName"),
        "sector": info.get("sector") or "Unknown",
        "industry": info.get("industry") or "",
        "price": price,
        "market_cap": num(info.get("marketCap")),
        "ev": num(info.get("enterpriseValue")),
        "ebitda_ttm": num(info.get("ebitda")),
        "total_debt": num(info.get("totalDebt")) or 0.0,
        "total_cash": num(info.get("totalCash")) or 0.0,
        # sharesOutstanding counts one share class only (GOOGL: class A, half the company);
        # impliedSharesOutstanding (= market cap / price) counts all of them
        "shares": num(info.get("impliedSharesOutstanding")) or
                  (num(info.get("marketCap")) / price if num(info.get("marketCap")) and price else None) or
                  num(info.get("sharesOutstanding")),
        "pe": num(info.get("trailingPE")) or num(info.get("forwardPE")),
        "pb": num(info.get("priceToBook")),
        "eps": num(info.get("trailingEps")),
        "book_ps": num(info.get("bookValue")),
        "roe": num(info.get("returnOnEquity")),
        "payout_ratio": num(info.get("payoutRatio")),
        "div_yield": (div_rate / price) if price else 0.0,
        "listed_years": listed_years,
        "momentum": momentum,
        "return_12m": return_12m,
        "last_trade": last_trade,
    }


# ── Raw metrics per ticker ───────────────────────────────────────────────────

def dcf_per_share(fcf, growth, net_debt, shares):
    """5-year FCF projection + terminal value, minus net debt, per share."""
    pv, cf = 0.0, fcf
    for yr in range(1, FCF_GROWTH_YEARS + 1):
        cf *= 1 + growth
        pv += cf / (1 + WACC) ** yr
    pv += cf * (1 + TERMINAL_GROWTH) / (WACC - TERMINAL_GROWTH) / (1 + WACC) ** FCF_GROWTH_YEARS
    return (pv - net_debt) / shares


def analyse_ticker(symbol, fundamentals=None):
    """Return (row, None) or (None, skip_reason)."""
    try:
        tk = yf.Ticker(symbol)
        m = retry(lambda: fetch_market(tk))
        if not m["price"] or not m["market_cap"]:
            return None, "no price / market cap (delisted?)"
        lt = m.get("last_trade")
        if lt is not None and (datetime.date.today() - lt).days > MAX_PRICE_AGE_DAYS:
            return None, f"no trades since {lt} (delisted?)"
        if m["market_cap"] < MIN_MARKET_CAP:
            return None, "market cap under $1B"
        if m["listed_years"] is not None and m["listed_years"] < MIN_LISTED_YEARS:
            return None, f"listed {m['listed_years']:.1f} yrs (< {MIN_LISTED_YEARS})"
        f = fundamentals or retry(lambda: fetch_fundamentals(tk))
    except Exception as e:
        return None, f"fetch error: {e}"

    is_fin = m["sector"] == "Financial Services" and not f["has_ebit"]
    mc, price = m["market_cap"], m["price"]
    net_debt = m["total_debt"] - m["total_cash"]
    ev = m["ev"] or (mc + net_debt)
    ebitda = m["ebitda_ttm"]
    ebit_n = f["ebit_avg3"]          # normalised (3y average) EBIT

    r = {
        "symbol": symbol,
        "name": (m["name"] or symbol)[:32],
        "sector": m["sector"],
        "industry": m["industry"],
        "is_financial": is_fin,
        "price": round(price, 2),
        "market_cap_b": round(mc / 1e9, 1),
        "listed_years": round(m["listed_years"]) if m["listed_years"] is not None else None,
        "pe": m["pe"] if m["pe"] and m["pe"] > 0 else None,
        "pb": m["pb"] if m["pb"] and m["pb"] > 0 else None,
        "ev_ebitda": None,
        "earnings_yield": None,
        "fcf_yield": None,
        "fv_dcf": None,
        "dcf_margin": None,
        "fcf_growth": f["fcf_growth"],
        "return_on_capital": None,
        "net_debt_ebitda": None,
        "interest_coverage": None,
        "fscore": f["fscore"] if f["fscore_max"] >= 6 else None,
        "fscore_max": f["fscore_max"],
        "div_yield": m["div_yield"],
        "buyback_yield": None,
        "shareholder_yield": None,
        "div_coverage": None,
        "payout_safety": None,
        "momentum": m["momentum"],
        "return_12m": m["return_12m"],
        # inputs for fair value (used in score())
        "_ev": ev, "_net_debt": net_debt, "_shares": m["shares"], "_ebit_n": ebit_n,
        "_eps": m["eps"], "_book_ps": m["book_ps"], "_roe": m["roe"],
        "_uses_pb": is_fin or m["sector"] == "Real Estate",
    }

    if not is_fin:
        if ev and ev > 0:
            if ebit_n is not None:
                r["earnings_yield"] = ebit_n / ev
            if f["fcf_avg3"] is not None:
                r["fcf_yield"] = f["fcf_avg3"] / ev
            if ebitda and ebitda > 0:
                r["ev_ebitda"] = ev / ebitda
        if f["fcf_avg3"] is not None and m["shares"]:
            iv = dcf_per_share(f["fcf_avg3"], f["fcf_growth"], net_debt, m["shares"]) if f["fcf_avg3"] > 0 else 0.0
            r["fv_dcf"] = max(iv, 0.0)
            r["dcf_margin"] = max((iv - price) / iv, -1.0) if iv > 0 else -1.0
        if f["ebit"] is not None and f["invested_capital"] and f["invested_capital"] > 0:
            r["return_on_capital"] = f["ebit"] * (1 - f["tax_rate"]) / f["invested_capital"]
        if ebitda and ebitda > 0:
            r["net_debt_ebitda"] = net_debt / ebitda
        if f["ebit"] is not None:
            ie = f["interest_expense"]
            r["interest_coverage"] = min(f["ebit"] / ie, 100.0) if ie else (100.0 if f["ebit"] > 0 else None)
    else:
        r["return_on_capital"] = m["roe"]

    if f["net_buyback_avg3"] is not None:
        r["buyback_yield"] = f["net_buyback_avg3"] / mc
        r["shareholder_yield"] = r["div_yield"] + r["buyback_yield"]

    # Payout safety: non-payers have nothing to cut → 1.0
    if r["div_yield"] <= 0 or f["dividends_paid_avg3"] <= 0:
        r["payout_safety"] = 1.0
    elif not is_fin and f["fcf_avg3"] is not None:
        cov = f["fcf_avg3"] / f["dividends_paid_avg3"]
        r["div_coverage"] = cov
        r["payout_safety"] = clip((cov - 0.5) / 1.5, 0.0, 1.0)            # 0.5x → 0, 2x+ → 1
    elif m["payout_ratio"] is not None:
        r["payout_safety"] = clip((1.0 - m["payout_ratio"]) / 0.6, 0.0, 1.0)  # ≤40% → 1, 100% → 0

    r["fundamentals"] = f
    return r, None


# ── Fair value, safety, ranking ──────────────────────────────────────────────

def pct_rank(df, col, higher_better=True, by_sector=False):
    s = pd.to_numeric(df[col], errors="coerce")
    if not higher_better:
        s = -s
    overall = s.rank(pct=True)
    if not by_sector:
        return overall
    peers = s.groupby(df["sector"]).transform("count")
    sector = s.groupby(df["sector"]).rank(pct=True)
    return sector.where(peers >= SECTOR_MIN_PEERS, overall)


def peer_median(df, values, mask):
    """Function sector -> median of `values` among rows in `mask` (sector, else universe)."""
    v = pd.Series(values, index=df.index)[mask].dropna()
    overall = v.median() if len(v) else None
    by_sector = v.groupby(df.loc[v.index, "sector"]).agg(["median", "count"])
    def get(sector):
        if sector in by_sector.index and by_sector.at[sector, "count"] >= SECTOR_MIN_PEERS:
            return float(by_sector.at[sector, "median"])
        return overall
    return get


def fair_values(df):
    """Attach fair-value estimates, margin of safety and valuation label to each row."""
    nonfin = ~df["is_financial"].astype(bool)
    ev_ebit = [r["_ev"] / r["_ebit_n"] if (not r["is_financial"] and r["_ebit_n"] and r["_ebit_n"] > 0
                                           and r["_ev"] and r["_ev"] > 0) else None
               for _, r in df.iterrows()]
    med_ev_ebit = peer_median(df, ev_ebit, nonfin)
    fin_pe = [r["pe"] if r["is_financial"] else None for _, r in df.iterrows()]
    fin_pe_vals = [x for x in fin_pe if not isna(x)]
    med_fin_pe = statistics.median(fin_pe_vals) if fin_pe_vals else None

    out = {k: [] for k in ["fair_values", "fair_value", "margin_of_safety", "upside",
                           "methods_agree", "methods_total", "valuation", "sector_ev_ebit"]}
    for _, r in df.iterrows():
        price, shares, nd = r["price"], r["_shares"], r["_net_debt"]
        methods = []
        if not r["is_financial"]:
            if not isna(r["fv_dcf"]):
                methods.append(("DCF", r["fv_dcf"]))
            ebit_n = r["_ebit_n"]
            if not isna(ebit_n) and shares:
                epv = (ebit_n * (1 - r["fundamentals"]["tax_rate"]) / WACC - nd) / shares if ebit_n > 0 else 0.0
                methods.append(("Earnings power", max(epv, 0.0)))
                mult = med_ev_ebit(r["sector"])
                if mult:
                    mv = (mult * ebit_n - nd) / shares if ebit_n > 0 else 0.0
                    methods.append(("Sector multiple", max(mv, 0.0)))
            out["sector_ev_ebit"].append(med_ev_ebit(r["sector"]))
        else:
            book, roe, eps = r["_book_ps"], r["_roe"], r["_eps"]
            if not isna(book) and not isna(roe):
                roe_c = min(roe, ROE_CAP)
                pbv = book * (roe_c - BANK_GROWTH) / (COST_OF_EQUITY - BANK_GROWTH)
                methods.append(("Justified P/B", max(pbv, 0.0)))
            if not isna(eps) and med_fin_pe:
                methods.append(("Sector P/E", max(eps, 0.0) * med_fin_pe))
            out["sector_ev_ebit"].append(None)

        vals = [v for _, v in methods]
        fv = statistics.median(vals) if vals else None
        agree = sum(v > price for v in vals)
        if fv and fv > 0:
            mos = max((fv - price) / fv, -1.0)   # cap: −100% = "far above fair value"
            upside = fv / price - 1
        else:
            mos = upside = None
        if mos is not None and mos >= MOS_THRESHOLD and agree >= MIN_METHODS_AGREE:
            label = "undervalued"
        elif mos is not None and mos >= 0:
            label = "fair"
        else:
            label = "overvalued"

        out["fair_values"].append([{"method": n, "value": round(v, 2)} for n, v in methods])
        out["fair_value"].append(fv)
        out["margin_of_safety"].append(mos)
        out["upside"].append(upside)
        out["methods_agree"].append(agree)
        out["methods_total"].append(len(methods))
        out["valuation"].append(label)
    for k, v in out.items():
        df[k] = v
    return df


def safety_checks(r):
    """The five safety checks: list of {check, ok, note}. note explains a failure."""
    f = r["fundamentals"]
    checks = []

    if r["is_financial"]:
        ok = not isna(f["net_income_avg3"]) and f["net_income_avg3"] > 0
        checks.append({"check": "profitable", "ok": ok, "note": None if ok else "Lost money over the last 3 years"})
    else:
        prof = not isna(f["net_income_avg3"]) and f["net_income_avg3"] > 0 and not isna(f["ebit_avg3"]) and f["ebit_avg3"] > 0
        cash = not isna(f["fcf_avg3"]) and f["fcf_avg3"] > 0
        note = None if prof and cash else ("Not reliably profitable" if not prof else "Burns more cash than it makes")
        checks.append({"check": "profitable", "ok": prof and cash, "note": note})

    if isna(r["fscore"]):
        checks.append({"check": "fscore", "ok": False, "note": "Not enough data to check financial health"})
    else:
        ok = r["fscore"] / r["fscore_max"] >= MIN_FSCORE_RATIO - 1e-9
        checks.append({"check": "fscore", "ok": ok,
                       "note": None if ok else f"Weakening finances (F-score {int(r['fscore'])}/{int(r['fscore_max'])})"})

    if r["is_financial"]:
        checks.append({"check": "debt", "ok": True, "note": None, "skipped": True})
    else:
        heavy = r["sector"] in HEAVY_DEBT_SECTORS
        cov_min = MIN_INTEREST_COVER_HEAVY if heavy else MIN_INTEREST_COVER
        nd_max = MAX_NET_DEBT_EBITDA_HEAVY if heavy else MAX_NET_DEBT_EBITDA
        cov, nd = r["interest_coverage"], r["net_debt_ebitda"]
        ok = (not isna(cov) and cov >= cov_min) or (not isna(nd) and nd <= nd_max)
        parts = []
        if not isna(nd):
            parts.append(f"debt {nd:.1f}× yearly profit")
        if not isna(cov):
            parts.append(f"interest covered {cov:.1f}×")
        checks.append({"check": "debt", "ok": ok,
                       "note": None if ok else "Heavy debt" + (f" ({', '.join(parts)})" if parts else "")})

    by = r["buyback_yield"]
    ok = isna(by) or by >= MAX_DILUTION
    checks.append({"check": "dilution", "ok": ok,
                   "note": None if ok else f"Keeps issuing new shares ({-by * 100:.1f}% a year)"})

    r12 = r["return_12m"]
    ok = isna(r12) or r12 >= MIN_RETURN_12M
    checks.append({"check": "falling", "ok": ok,
                   "note": None if ok else f"Price crashing ({r12 * 100:.0f}% in 12 months)"})
    return checks


def score(df):
    # Percentile evidence (cell tints) — not used for ranking
    sub = pd.DataFrame(index=df.index)
    sub["earnings_yield"] = pct_rank(df, "earnings_yield")
    sub["fcf_yield"] = pct_rank(df, "fcf_yield")
    sub["dcf_margin"] = pct_rank(df, "dcf_margin")
    sub["pe_relative"] = pct_rank(df, "pe", higher_better=False, by_sector=True)
    df["_multiple"] = [r["pb"] if r["_uses_pb"] else r["ev_ebitda"] for _, r in df.iterrows()]
    sub["multiple_relative"] = pct_rank(df, "_multiple", higher_better=False, by_sector=True)
    sub["return_on_capital"] = pct_rank(df, "return_on_capital")
    lev = pct_rank(df, "net_debt_ebitda", higher_better=False, by_sector=True)
    cov = pct_rank(df, "interest_coverage", by_sector=True)
    sub["balance_sheet"] = pd.concat([lev, cov], axis=1).mean(axis=1, skipna=True)
    sub["fscore"] = pd.to_numeric(df["fscore"], errors="coerce") / df["fscore_max"].replace(0, np.nan)
    sub["shareholder_yield"] = pct_rank(df, "shareholder_yield")
    sub["payout_safety"] = pd.to_numeric(df["payout_safety"], errors="coerce")
    sub["momentum"] = pct_rank(df, "momentum")

    def weighted(i, keys, weights=None):
        fin = bool(df.at[i, "is_financial"])
        total = den = 0.0
        for k in keys:
            if fin and k in FINANCIAL_NA:
                continue
            w = (weights or {}).get(k, 1.0)
            v = sub.at[i, k]
            total += w * (0.0 if pd.isna(v) else float(v))
            den += w
        return round(total / den, 3) if den else None

    df["grade"] = [weighted(i, GRADE_WEIGHTS, GRADE_WEIGHTS) for i in df.index]
    for g, keys in EVIDENCE.items():
        df[f"{g}_score"] = [weighted(i, keys) for i in df.index]
    df["sub_scores"] = [
        {k: (None if (df.at[i, "is_financial"] and k in FINANCIAL_NA) or pd.isna(sub.at[i, k])
             else round(float(sub.at[i, k]), 3)) for k in sub.columns}
        for i in df.index
    ]

    # Fair value, safety, tiers
    df = fair_values(df)
    df["checks"] = [safety_checks(r) for _, r in df.iterrows()]
    df["risks"] = [[c["note"] for c in cs if not c["ok"]] for cs in df["checks"]]
    df["safe"] = [not x for x in df["risks"]]
    df["tier"] = [0 if v == "undervalued" and s else 1 if v == "undervalued" else 2
                  for v, s in zip(df["valuation"], df["safe"])]
    lo, hi = EXPECTED_GROWTH_RANGE
    df["expected_return"] = [
        None if isna(r["shareholder_yield"]) else
        r["shareholder_yield"] + (BANK_GROWTH if r["is_financial"] else clip(r["fcf_growth"], lo, hi))
        for _, r in df.iterrows()
    ]
    df["_sort_mos"] = [-9.0 if isna(x) else x for x in df["margin_of_safety"]]
    return df.sort_values(["tier", "_sort_mos"], ascending=[True, False]).reset_index(drop=True)


def to_output_rows(df):
    pct = lambda v, d=1: None if isna(v) else round(float(v) * 100, d)
    rnd = lambda v, d=2: None if isna(v) else round(float(v), d)
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "symbol": r["symbol"], "name": r["name"], "sector": r["sector"], "industry": r["industry"],
            "is_financial": bool(r["is_financial"]),
            "price": r["price"], "market_cap_b": r["market_cap_b"],
            "listed_years": None if isna(r["listed_years"]) else int(r["listed_years"]),
            # valuation
            "tier": int(r["tier"]), "valuation": r["valuation"], "safe": bool(r["safe"]), "risks": r["risks"], "checks": r["checks"],
            "fair_value": rnd(r["fair_value"]), "fair_values": r["fair_values"],
            "margin_of_safety": pct(r["margin_of_safety"]), "upside_pct": pct(r["upside"]),
            "methods_agree": int(r["methods_agree"]), "methods_total": int(r["methods_total"]),
            "expected_return_pct": pct(r["expected_return"]),
            "sector_ev_ebit": rnd(r["sector_ev_ebit"], 1),
            # evidence
            "pe": rnd(r["pe"], 1), "pb": rnd(r["pb"]), "ev_ebitda": rnd(r["ev_ebitda"], 1),
            "earnings_yield_pct": pct(r["earnings_yield"], 2), "fcf_yield_pct": pct(r["fcf_yield"], 2),
            "dcf_margin_pct": pct(r["dcf_margin"]), "fcf_growth_pct": pct(r["fcf_growth"]),
            "return_on_capital_pct": pct(r["return_on_capital"]),
            "net_debt_ebitda": rnd(r["net_debt_ebitda"]), "interest_coverage": rnd(r["interest_coverage"], 1),
            "fscore": None if isna(r["fscore"]) else int(r["fscore"]), "fscore_max": int(r["fscore_max"]),
            "div_yield_pct": pct(r["div_yield"], 2), "buyback_yield_pct": pct(r["buyback_yield"], 2),
            "shareholder_yield_pct": pct(r["shareholder_yield"], 2), "div_coverage": rnd(r["div_coverage"]),
            "momentum_pct": pct(r["momentum"]), "return_12m_pct": pct(r["return_12m"]),
            "value_score": r["value_score"], "quality_score": r["quality_score"],
            "returns_score": r["returns_score"], "grade": r["grade"],
            "sub_scores": r["sub_scores"],
            "fundamentals": r["fundamentals"],
        })
    return rows


# ── Entry point ──────────────────────────────────────────────────────────────

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    p = argparse.ArgumentParser(description="Undervalued US Stock Screener (model v3)")
    p.add_argument("--quick", action="store_true",
                   help="Refresh prices only; reuse fundamentals from --base")
    p.add_argument("--base", default=os.path.join(here, "..", "site", "data", "weekly.json"),
                   help="Full-scan JSON to take fundamentals from in --quick mode")
    p.add_argument("--top", type=int, default=30)
    p.add_argument("--universe", nargs="+", help="Override ticker universe")
    p.add_argument("--output", help="Save full results to JSON (e.g. data/weekly.json)")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--min-coverage", type=float, default=0.85,
                   help="Fail without writing if fewer than this share of tickers return data")
    args = p.parse_args()

    universe = args.universe or TICKER_UNIVERSE
    base_fund = {}
    if args.quick:
        with open(args.base) as fh:
            base = json.load(fh)
        if base.get("model_version") != MODEL_VERSION:
            sys.exit(f"--quick needs a model v{MODEL_VERSION} full scan in {args.base}")
        base_fund = {r["symbol"]: r["fundamentals"] for r in base["results"]}
        universe = [s for s in universe if s in base_fund]

    print(f"\n  Undervalued US Stock Screener v{MODEL_VERSION}  |  {datetime.date.today()}  |  "
          f"{len(universe)} tickers  |  {'quick' if args.quick else 'full'} scan\n")

    done = 0
    def work(sym):
        nonlocal done
        res = analyse_ticker(sym, base_fund.get(sym))
        done += 1
        print(f"  [{done:>3}/{len(universe)}] {sym:<8}", end="\r", flush=True)
        return sym, res

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        outcomes = list(ex.map(work, universe))
    print(" " * 40, end="\r")

    rows, skipped = [], []
    for sym, (row, reason) in outcomes:
        if row:
            rows.append(row)
        else:
            skipped.append({"symbol": sym, "reason": reason})
    coverage = len(rows) / len(universe) if universe else 0
    if coverage < args.min_coverage:
        fetch_errors = sum(1 for s in skipped if s["reason"].startswith("fetch error"))
        print(f"\n  Only {len(rows)}/{len(universe)} tickers returned data ({coverage:.0%}, "
              f"{fetch_errors} fetch errors) — below --min-coverage {args.min_coverage:.0%}. Nothing written.",
              file=sys.stderr)
        for s in skipped[:10]:
            print(f"    {s['symbol']}: {s['reason']}", file=sys.stderr)
        sys.exit(2)

    df = score(pd.DataFrame(rows))
    out_rows = to_output_rows(df)

    tier_name = {0: "UNDERVALUED", 1: "RISKY", 2: ""}
    def f(v, fmt, mul=1):
        return "—" if isna(v) else format(float(v) * mul, fmt)
    table = [[i + 1, r["symbol"], r["name"][:22], tier_name[r["tier"]], f(r["price"], ".2f"),
              f(r["fair_value"], ".2f"), f(r["margin_of_safety"], ".0f", 100),
              f"{r['methods_agree']}/{r['methods_total']}", f(r["grade"], ".0f", 100),
              "; ".join(r["risks"])[:48]]
             for i, (_, r) in enumerate(df.head(args.top).iterrows())]
    print(tabulate(table, headers=["#", "Sym", "Name", "Tier", "Price", "Fair", "MoS%", "Agree",
                                   "Grade", "Risks"], tablefmt="rounded_outline"))
    counts = df["tier"].value_counts().to_dict()
    print(f"\n  Undervalued & safe: {counts.get(0, 0)}  |  Undervalued but risky: {counts.get(1, 0)}  |  "
          f"Not undervalued: {counts.get(2, 0)}")
    if skipped:
        print("  Skipped: " + ", ".join(f"{s['symbol']} ({s['reason']})" for s in skipped))

    if args.output:
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        payload = {
            "generated_at": datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z"),
            "model_version": MODEL_VERSION,
            "run_type": "daily" if args.quick else "weekly",
            "universe_size": len(universe),
            "grade_weights": GRADE_WEIGHTS,
            "evidence": EVIDENCE,
            "model": {
                "mos_threshold": MOS_THRESHOLD,
                "min_methods_agree": MIN_METHODS_AGREE,
                "wacc": WACC,
                "terminal_growth": TERMINAL_GROWTH,
                "fcf_growth_years": FCF_GROWTH_YEARS,
                "fcf_growth_range": [FCF_GROWTH_MIN, FCF_GROWTH_MAX],
                "cost_of_equity": COST_OF_EQUITY,
                "bank_growth": BANK_GROWTH,
                "min_fscore": "5/9",
                "min_interest_cover": MIN_INTEREST_COVER,
                "max_net_debt_ebitda": MAX_NET_DEBT_EBITDA,
                "max_dilution": MAX_DILUTION,
                "min_return_12m": MIN_RETURN_12M,
                "min_listed_years": MIN_LISTED_YEARS,
                "min_market_cap_b": MIN_MARKET_CAP / 1e9,
            },
            "counts": {"undervalued_safe": counts.get(0, 0), "undervalued_risky": counts.get(1, 0),
                       "not_undervalued": counts.get(2, 0)},
            "skipped": skipped,
            "results": out_rows,
        }

        def clean(o):
            if isinstance(o, (np.floating, np.integer, np.bool_)):
                o = o.item()
            if isinstance(o, float):
                return o if math.isfinite(o) else None
            if isinstance(o, dict):
                return {k: clean(v) for k, v in o.items()}
            if isinstance(o, list):
                return [clean(v) for v in o]
            return o

        with open(args.output, "w") as fh:
            json.dump(clean(payload), fh, indent=1)
        print(f"\n  Saved → {args.output}")


if __name__ == "__main__":
    main()
