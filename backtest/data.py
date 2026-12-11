"""
Historical data for the backtest, cached in backtest/.cache/.

  Prices      Yahoo daily bars (split-adjusted Open/Close, Adj Close, dividends, splits).
  Statements  SEC EDGAR XBRL "company facts": every 10-K value with the date it was
              filed, so a scan on any past day sees only what had been published.
              They are turned into frames shaped like yfinance's annual statements
              (rows named as Yahoo names them, columns = fiscal year ends, newest
              first), so the screener's own code reads them unchanged.
"""
import json
import os
import pickle
import time
import urllib.request

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, ".cache")
PRICE_START = "2014-01-01"
PRICE_MAX_AGE_H = 20
EDGAR_MAX_AGE_H = 24 * 7
# SEC asks automated clients to identify themselves. Override with SEC_USER_AGENT in .env.
SEC_UA = os.environ.get("SEC_USER_AGENT", "bavni-pari-backtest admin@example.com")

# Delisted since (missing from SEC's current ticker list), or moved to a new registrant
# whose filings don't include the 10-K history yet (XOM, 2026)
EXTRA_CIKS = {"AVB": 915912, "EQR": 906107, "XOM": 34088}

# Companies Yahoo reports without EBIT: the screener values them as banks (P/B, P/E).
# Mirrors is_financial in the live scan.
NO_EBIT = {"JPM", "BAC", "WFC", "GS", "MS", "USB", "PNC", "TFC", "COF", "SCHW", "AXP", "PRU"}


def _fresh(path, hours):
    return os.path.exists(path) and time.time() - os.path.getmtime(path) < hours * 3600


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": SEC_UA, "Accept-Encoding": "identity"})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception:
            if i == 3:
                raise
            time.sleep(2 + 3 * i)


# ── Prices ───────────────────────────────────────────────────────────────────

def prices(sym):
    """{'hist': DataFrame indexed by date, 'info': {...}} — cached for PRICE_MAX_AGE_H hours."""
    os.makedirs(os.path.join(CACHE, "prices"), exist_ok=True)
    path = os.path.join(CACHE, "prices", sym + ".pkl")
    if _fresh(path, PRICE_MAX_AGE_H):
        return pickle.load(open(path, "rb"))
    import yfinance as yf
    tk = yf.Ticker(sym)
    for i in range(3):
        try:
            hist = tk.history(start=PRICE_START, auto_adjust=False, actions=True)
            break
        except Exception:
            if i == 2:
                raise
            time.sleep(3 + 3 * i)
    hist.index = pd.to_datetime([x.strftime("%Y-%m-%d") for x in hist.index])
    hist = hist[~hist.index.duplicated(keep="last")]
    info = {}
    if "=" not in sym and not sym.endswith(".DE") and sym != "SPY":
        try:
            i = tk.info or {}
            info = {k: i.get(k) for k in ("sector", "industry", "shortName", "firstTradeDateMilliseconds")}
        except Exception:
            pass
    d = {"hist": hist, "info": info}
    pickle.dump(d, open(path, "wb"))
    return d


# ── EDGAR ────────────────────────────────────────────────────────────────────

# yfinance row name → XBRL concepts, first one with a value wins (per year)
FLOW = {
    "Total Revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                      "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                      "RevenuesNetOfInterestExpense"],
    "Gross Profit": ["GrossProfit"],
    "Cost Of Revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
    "Operating Income": ["OperatingIncomeLoss"],
    "Pretax Income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                      "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "Tax Provision": ["IncomeTaxExpenseBenefit"],
    "Interest Expense": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
                         "InterestAndDebtExpense", "InterestExpenseBorrowings", "InterestExpenseLongTermDebt",
                         "InterestExpenseOperating", "InterestPaidNet", "InterestPaid"],
    "Net Income": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "D&A": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
            "DepreciationAndAmortization", "Depreciation"],
    "Operating Cash Flow": ["NetCashProvidedByUsedInOperatingActivities",
                            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "Capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PaymentsToAcquireOilAndGasPropertyAndEquipment", "PaymentsToAcquireOilAndGasProperty",
              "PaymentsForConstructionInProcess", "PaymentsToAcquireOtherPropertyPlantAndEquipment",
              "PaymentsToAcquireOtherProductiveAssets", "PaymentsForCapitalImprovements"],
    "Lease Capex": ["PaymentsToAcquireEquipmentOnLease"],      # cars / machines leased out (GM, DE)
    "Dividends": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfOrdinaryDividends"],
    "Repurchase": ["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"],
    "Issuance": ["ProceedsFromIssuanceOfCommonStock", "ProceedsFromStockOptionsExercised",
                 "ProceedsFromIssuanceOfSharesUnderIncentiveAndShareBasedCompensationPlansIncludingStockOptions"],
    "Shares": ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"],
    "EPS": ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
}
INSTANT = {
    "Total Assets": ["Assets"],
    "Current Assets": ["AssetsCurrent"],
    "Current Liabilities": ["LiabilitiesCurrent"],
    "Long Term Debt": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "LongTermDebt"],
    "Debt Combined": ["DebtLongtermAndShorttermCombinedAmount", "DebtAndCapitalLeaseObligations"],
    "LTD Total": ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
                  "LongTermNotesAndLoans", "LongTermNotesPayable"],
    "LTD Current": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "Short Debt": ["ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings"],
    # Yahoo's Total Debt includes lease liabilities
    "Op Lease": ["OperatingLeaseLiability"],
    "Op Lease NC": ["OperatingLeaseLiabilityNoncurrent"],
    "Op Lease C": ["OperatingLeaseLiabilityCurrent"],
    "Fin Lease": ["FinanceLeaseLiability"],
    "Fin Lease NC": ["FinanceLeaseLiabilityNoncurrent"],
    "Fin Lease C": ["FinanceLeaseLiabilityCurrent"],
    "Cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash"],
    "ST Investments": ["ShortTermInvestments", "MarketableSecuritiesCurrent",
                       "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "OtherShortTermInvestments",
                       "HeldToMaturitySecuritiesCurrent"],
    "Shares Out": ["CommonStockSharesOutstanding"],
    "Stockholders Equity": ["StockholdersEquity",
                            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
}
WANTED = {c for cs in list(FLOW.values()) + list(INSTANT.values()) for c in cs}


def cik_map():
    path = os.path.join(CACHE, "sec_tickers.json")
    if not _fresh(path, EDGAR_MAX_AGE_H):
        os.makedirs(CACHE, exist_ok=True)
        json.dump(_get("https://www.sec.gov/files/company_tickers.json"), open(path, "w"))
    m = {v["ticker"]: v["cik_str"] for v in json.load(open(path)).values()}
    return {**m, **EXTRA_CIKS}


def edgar_facts(sym, cik):
    """Only the 10-K facts we use: {concept: [(end, start|None, val, filed), ...]}, cached."""
    os.makedirs(os.path.join(CACHE, "edgar"), exist_ok=True)
    path = os.path.join(CACHE, "edgar", sym + ".json")
    if _fresh(path, EDGAR_MAX_AGE_H):
        return json.load(open(path))
    raw = _get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json")
    time.sleep(0.15)   # SEC allows 10 requests a second
    out = {}
    for concept, body in raw.get("facts", {}).get("us-gaap", {}).items():
        if concept not in WANTED:
            continue
        for unit, facts in body["units"].items():
            if unit not in ("USD", "shares", "USD/shares"):
                continue
            rows = [(f["end"], f.get("start"), f["val"], f["filed"]) for f in facts
                    if f.get("form") in ("10-K", "10-K/A", "10-KT") and f.get("fp") == "FY"]
            if rows:
                out[concept] = rows
    json.dump(out, open(path, "w"))
    return out


class Statements:
    """Point-in-time annual statements for one company."""

    def __init__(self, facts, splits, bank):
        self.bank = bank
        self.splits = splits            # [(date, factor)] real stock splits only
        self.facts = {}
        for c, rows in facts.items():
            keep = []
            for end, start, val, filed in rows:
                if start is not None:
                    days = (pd.Timestamp(end) - pd.Timestamp(start)).days
                    if not 340 <= days <= 380:
                        continue                       # quarters / odd periods
                keep.append((pd.Timestamp(end), pd.Timestamp(filed), float(val)))
            self.facts[c] = sorted(keep, key=lambda x: x[1])
        self.filings = sorted({f for rows in self.facts.values() for _, f, _ in rows})
        self._cache = {}

    def split_factor(self, after, upto):
        f = 1.0
        for d, k in self.splits:
            if after < d <= upto:
                f *= k
        return f

    def _values(self, concepts, asof, shares=False):
        """{fiscal year end: value} from the latest filing on or before asof, per concept in order."""
        out = {}
        for c in concepts:
            for end, filed, val in self.facts.get(c, []):
                if filed > asof:
                    break
                if end in out and out[end][0] != c:
                    continue                           # an earlier concept already has this year
                if shares:
                    val *= self.split_factor(filed, asof)   # into today's (asof) share units
                out[end] = (c, val, filed)
        return {e: (v, f) for e, (c, v, f) in out.items()}

    def asof(self, asof):
        """(inc, bal, cf, info) as published by `asof`, or None."""
        n = sum(1 for f in self.filings if f <= asof)
        if n == 0:
            return None
        # values only change when a filing lands or a split happens
        key = (n, sum(1 for d, _ in self.splits if d <= asof))
        if key in self._cache:
            return self._cache[key]
        V = {k: self._values(cs, asof, shares=(k == "Shares")) for k, cs in {**FLOW, **INSTANT}.items()}
        ends = sorted({e for k in ("Net Income", "Total Revenue", "Operating Cash Flow") for e in V[k]},
                      reverse=True)[:5]
        if not ends:
            self._cache[key] = None
            return None

        def at(k, e, tol=10):
            d = V[k]
            if e in d:
                return d[e][0]
            for e2, (v, _) in d.items():
                if abs((e2 - e).days) <= tol:
                    return v
            return None

        rows = {}
        for e in ends:
            ni, pre, tax, ie = at("Net Income", e), at("Pretax Income", e), at("Tax Provision", e), at("Interest Expense", e)
            rev, gp, cogs = at("Total Revenue", e), at("Gross Profit", e), at("Cost Of Revenue", e)
            if gp is None and rev is not None and cogs is not None:
                gp = rev - cogs
            # Yahoo's EBIT = pretax income + interest expense; fall back to operating income
            ebit = None
            if not self.bank:
                ebit = pre + (ie or 0.0) if pre is not None else at("Operating Income", e)
            da = at("D&A", e)
            ocf, capex = at("Operating Cash Flow", e), (at("Capex", e) or 0.0) + (at("Lease Capex", e) or 0.0)
            ltd_total = at("LTD Total", e)
            if ltd_total is None:
                ltd_nc, ltd_c = at("Long Term Debt", e), at("LTD Current", e)
                ltd_total = (ltd_nc or 0.0) + (ltd_c or 0.0) if (ltd_nc is not None or ltd_c is not None) else None
            def pair(total, nc, c):
                t = at(total, e)
                if t is not None:
                    return t
                a, b = at(nc, e), at(c, e)
                return (a or 0.0) + (b or 0.0)
            leases = pair("Op Lease", "Op Lease NC", "Op Lease C") + pair("Fin Lease", "Fin Lease NC", "Fin Lease C")
            combined = at("Debt Combined", e)
            debt = (combined if combined is not None else (ltd_total or 0.0) + (at("Short Debt", e) or 0.0)) + leases
            cash = (at("Cash", e) or 0.0) + (at("ST Investments", e) or 0.0)
            eq = at("Stockholders Equity", e)
            div, rep, iss = at("Dividends", e), at("Repurchase", e), at("Issuance", e)
            rows[e] = {
                # income statement
                "Total Revenue": rev, "Gross Profit": gp, "Net Income": ni,
                "EBIT": ebit, "Operating Income": None if self.bank else at("Operating Income", e),
                "EBITDA": ebit + da if ebit is not None and da is not None else None,
                "Interest Expense": ie,
                "Tax Rate For Calcs": (tax / pre) if tax is not None and pre and pre > 0 else None,
                # balance sheet
                "Total Assets": at("Total Assets", e), "Current Assets": at("Current Assets", e),
                "Current Liabilities": at("Current Liabilities", e), "Long Term Debt": at("Long Term Debt", e),
                "Total Debt": debt, "Cash Cash Equivalents And Short Term Investments": cash,
                "Stockholders Equity": eq,
                "Invested Capital": eq + debt if eq is not None else None,
                "Ordinary Shares Number": shares_of(at("Shares", e, tol=40), ni, at("EPS", e), at("Shares Out", e)),
                # cash flow (Yahoo's signs: money out is negative)
                "Operating Cash Flow": ocf,
                "Free Cash Flow": ocf - capex if ocf is not None else None,
                "Cash Dividends Paid": -abs(div) if div is not None else None,
                "Repurchase Of Capital Stock": -abs(rep) if rep is not None else None,
                "Issuance Of Capital Stock": abs(iss) if iss is not None else None,
            }
        df = pd.DataFrame(rows)[ends]                  # rows × fiscal year ends, newest first
        df = df.astype(float)
        if self.bank:
            df = df.drop(index=["EBIT", "Operating Income", "EBITDA"])
        last_filed = max(f for f in self.filings if f <= asof)
        out = (df, df, df, {"fy_end": ends[0], "filed": last_filed})
        self._cache[key] = out
        return out


def shares_of(weighted, ni, eps, outstanding):
    """Diluted share count. Some filers tag it in millions (MCD: 716.4). Without it: net income ÷
    diluted EPS, else shares outstanding at year end. Companies that tag share counts only per
    class (V, BRK-B) get none and are left out."""
    if weighted is not None and 0 < weighted < 1e5:
        weighted *= 1e6
    if weighted:
        return weighted
    if ni and eps and eps > 0 and ni > 0:
        return ni / eps
    return outstanding or None


def real_splits(hist):
    """Yahoo also books spin-offs as 'splits' (e.g. 1.067). Keep the genuine share splits only."""
    out = []
    for d, f in hist["Stock Splits"][hist["Stock Splits"] > 0].items():
        f = float(f)
        if any(abs(x * k - round(x * k)) < 0.01 and round(x * k) > 0 for x in (f, 1 / f) for k in (1, 2, 3, 4)):
            out.append((d, f))
    return out
