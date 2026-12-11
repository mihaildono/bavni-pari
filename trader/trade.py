#!/usr/bin/env python3
"""
Bavni Pari paper-trading bot (Alpaca)
=====================================
Trades a paper (demo) Alpaca account from the screener's latest scan, then
writes site/data/portfolio.json for the "The bot" page.

Rules
  Buy      Stocks in the "undervalued and safe" group (30%+ discount, all
           safety checks passed), the same amount of money in each. (Backtests
           2019–2026: sizing by discount did no better; the deepest discounts
           are often the shakiest estimates.)
  Limits   No position above 20% of the account; 5% always stays in cash.
           With few picks the caps leave the rest in cash.
  Hold     A stock bought earlier stays while its discount is 10–30% and it
           still passes the safety checks. It isn't topped up.
  Slack    A stock it already owns is judged on looser safety limits than a
           new buy (HOLD_LIMITS), so a stock sitting on a limit isn't sold and
           bought back day after day. A price fall alone never sells a stock it
           owns: the falling-knife check only blocks new buys. (Backtests: selling
           after big falls sold near the bottom, e.g. March 2020.)
           Missing data never triggers a sale, and neither does a ticker the
           scan couldn't fetch that day.
  Sell     All of it, when the discount falls below 10% (price has nearly
           reached fair value), when it clearly fails a safety check, or when
           it drops out of the screen.
  Resize   A pick is only resized when it's more than 25% away from its
           target, so small price moves don't cause trades.

Run every US trading day after the open (see .github/workflows/trade.yml).

Usage (keys come from the environment, or from .env in the repo root)
  python3 trader/trade.py                  # trade (if the market is open) + snapshot
  python3 trader/trade.py --snapshot-only  # read the account, show the plan, update the page; no orders
  python3 trader/trade.py --simulate       # no account: show the plan for $100k of cash
"""

import argparse
import datetime as dt
import json
import math
import os
import secrets
import sys
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "site", "data")
ENV_FILE = os.path.join(HERE, "..", ".env")


def load_env(path=ENV_FILE):
    """Read KEY=value lines from .env for local runs. Real environment variables win (CI uses secrets)."""
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.removeprefix("export ").partition("=")
                key, value = key.strip(), value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except FileNotFoundError:
        pass

SELL_MOS = 0.10          # sell when the discount falls below this
MAX_WEIGHT = 0.20        # largest position, as a share of the account
CASH_BUFFER = 0.05       # always kept in cash
REBALANCE_BAND = 0.25    # resize a pick only when it's this far from target
MIN_ORDER = 50.0         # dollars; skip smaller orders
SIM_EQUITY = 100_000.0

# Safety limits for stocks the bot already owns: looser than the screener's limits for a
# new buy (in brackets), so a stock hovering on a limit isn't sold and re-bought daily.
HOLD_LIMITS = {
    "min_return_12m": None,       # (-40%) falling knife: None = a fall alone never sells an owned stock
    "min_fscore_ratio": 4 / 9,    # (5/9)  Piotroski F-score
    "max_dilution": -0.03,        # (-2%)  net share issuance a year
    "min_interest_cover": 2.0,    # (3x)   or ...
    "max_net_debt_ebitda": 4.0,   # (3x)
    "min_interest_cover_heavy": 1.5,    # (2x) utilities and REITs
    "max_net_debt_ebitda_heavy": 7.0,   # (6x)
}
HEAVY_DEBT_SECTORS = {"Utilities", "Real Estate"}

WEIGHTING = "equal"      # "equal": the same for each pick · "discount": in proportion to the discount
NY = ZoneInfo("America/New_York")   # trading days are New York dates

REASONS = {               # client_order_id code → plain words for the page
    "new": "New pick: bought",
    "add": "Topped up to its target size",
    "trim": "Trimmed back to its target size",
    "fair": "Sold: price reached fair value",
    "safety": "Sold: failed a safety check",
    "gone": "Sold: no longer in the screen",
}


# ── Scan data ────────────────────────────────────────────────────────────────

def load_scan():
    """Newest scan of the current model, same rule as the website."""
    def read(name):
        try:
            with open(os.path.join(DATA, name)) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None
    weekly, daily = read("weekly.json"), read("daily.json")
    if daily and weekly and daily.get("model_version") == weekly.get("model_version") \
            and daily["generated_at"] > weekly["generated_at"]:
        return daily
    if not weekly:
        sys.exit("No scan data in site/data — run the screener first.")
    return weekly


def to_alpaca(sym):
    return sym.replace("-", ".")      # BRK-B → BRK.B


def from_alpaca(sym):
    return sym.replace(".", "-")


def still_safe(r):
    """Safe enough to keep a stock the bot already owns (looser than a new buy).
    Each failed check is re-tested on HOLD_LIMITS; missing data counts as a pass."""
    if r.get("safe"):
        return True
    L = HOLD_LIMITS
    for c in r.get("checks") or []:
        if c.get("ok"):
            continue
        k = c["check"]
        if k == "profitable":
            return False                                   # no slack on losing money
        if k == "fscore":
            if r.get("fscore") is not None and r.get("fscore_max") and \
                    r["fscore"] / r["fscore_max"] < L["min_fscore_ratio"] - 1e-9:
                return False
        elif k == "debt":
            heavy = r.get("sector") in HEAVY_DEBT_SECTORS
            cov_min = L["min_interest_cover_heavy" if heavy else "min_interest_cover"]
            nd_max = L["max_net_debt_ebitda_heavy" if heavy else "max_net_debt_ebitda"]
            cov, nd = r.get("interest_coverage"), r.get("net_debt_ebitda")
            if (cov is not None or nd is not None) and not (
                    (cov is not None and cov >= cov_min) or (nd is not None and nd <= nd_max)):
                return False
        elif k == "dilution":
            by = r.get("buyback_yield_pct")
            if by is not None and by / 100 < L["max_dilution"]:
                return False
        elif k == "falling":
            r12 = r.get("return_12m_pct")
            if L["min_return_12m"] is not None and r12 is not None and r12 / 100 < L["min_return_12m"]:
                return False
    return True


# ── Sizing ───────────────────────────────────────────────────────────────────

def target_weights(picks, budget):
    """Equal weights (or proportional to discount, see WEIGHTING), each capped at MAX_WEIGHT, summing to ≤ budget."""
    weights = {}
    free = {r["symbol"]: (1.0 if WEIGHTING == "equal" else max(r["margin_of_safety"], 0.0)) for r in picks}
    left = budget
    while free and left > 1e-9:
        total = sum(free.values())
        if total <= 0:
            break
        raw = {s: left * m / total for s, m in free.items()}
        capped = {s for s, w in raw.items() if w > MAX_WEIGHT}
        if not capped:
            weights.update(raw)
            break
        for s in capped:
            weights[s] = MAX_WEIGHT
            left -= MAX_WEIGHT
            del free[s]
    return weights


def plan(scan, equity, holdings):
    """
    holdings: {symbol: {"value": market value, "qty": shares, "price": last price}}
    Returns (actions, targets). Each action: dict(symbol, side, reason, value, all).
    """
    by_sym = {r["symbol"]: r for r in scan["results"]}
    # Tickers the scan couldn't fetch today (e.g. Yahoo rate-limiting) aren't "gone": keep them
    glitch = {s["symbol"] for s in scan.get("skipped", []) if str(s.get("reason", "")).startswith("fetch error")}
    actions, hold_value = [], 0.0

    for sym, h in holdings.items():
        r = by_sym.get(sym)
        if r is None and sym in glitch:
            hold_value += h["value"]
        elif r is None:
            actions.append(dict(symbol=sym, side="sell", reason="gone", value=h["value"], all=True))
        elif not still_safe(r):
            actions.append(dict(symbol=sym, side="sell", reason="safety", value=h["value"], all=True))
        elif r["margin_of_safety"] is None or r["margin_of_safety"] < SELL_MOS * 100:
            actions.append(dict(symbol=sym, side="sell", reason="fair", value=h["value"], all=True))
        elif r["tier"] != 0:
            hold_value += h["value"]                     # 10–30% discount: keep, don't add

    picks = [r for r in scan["results"] if r["tier"] == 0 and r["margin_of_safety"] is not None]
    budget = max(0.0, 1 - CASH_BUFFER - hold_value / equity) if equity > 0 else 0.0
    weights = target_weights(picks, budget)

    for sym, w in weights.items():
        target = w * equity
        current = holdings.get(sym, {}).get("value", 0.0)
        if current == 0:
            if target >= MIN_ORDER:
                actions.append(dict(symbol=sym, side="buy", reason="new", value=target, all=False,
                                    price=by_sym[sym]["price"]))
            continue
        diff = target - current
        if abs(diff) > REBALANCE_BAND * target and abs(diff) >= MIN_ORDER:
            actions.append(dict(symbol=sym, side="buy" if diff > 0 else "sell",
                                reason="add" if diff > 0 else "trim", value=abs(diff), all=False))

    actions.sort(key=lambda a: a["side"] != "sell")     # sells first, to free cash
    return actions, weights


# ── Alpaca ───────────────────────────────────────────────────────────────────

def client():
    from alpaca.trading.client import TradingClient
    key, secret = os.environ.get("ALPACA_KEY"), os.environ.get("ALPACA_SECRET")
    if not key or not secret:
        sys.exit("Set ALPACA_KEY and ALPACA_SECRET: in .env for local runs, or as repository secrets on GitHub "
                 "(Settings → Secrets and variables → Actions).")
    if not key.startswith("PK"):
        sys.exit("Refusing to run: ALPACA_KEY doesn't look like a paper-trading key (paper keys start with PK).")
    return TradingClient(key, secret, paper=True)


def holdings_of(tc):
    out = {}
    for p in tc.get_all_positions():
        out[from_alpaca(p.symbol)] = {
            "qty": float(p.qty), "value": float(p.market_value), "price": float(p.current_price),
            "avg_entry": float(p.avg_entry_price), "pl": float(p.unrealized_pl),
            "pl_pct": float(p.unrealized_plpc) * 100,
        }
    return out


def order_id(reason, sym):
    day = dt.datetime.now(dt.UTC).strftime("%y%m%d")
    return f"bp-{reason}-{day}-{to_alpaca(sym)}-{secrets.token_hex(2)}"[:48]


def execute(tc, actions, holdings):
    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce

    done = []
    sells = [a for a in actions if a["side"] == "sell"]
    buys = [a for a in actions if a["side"] == "buy"]

    for a in sells:
        sym = a["symbol"]
        try:
            h = holdings[sym]
            if a["all"]:
                qty = h["qty"]                      # the whole position, fractions included
            else:
                qty = a["value"] / h["price"]
                asset = tc.get_asset(to_alpaca(sym))
                qty = round(qty, 6) if asset.fractionable else math.floor(qty)
            if qty <= 0:
                continue
            tc.submit_order(MarketOrderRequest(symbol=to_alpaca(sym), qty=qty, side=OrderSide.SELL,
                                               time_in_force=TimeInForce.DAY,
                                               client_order_id=order_id(a["reason"], sym)))
            done.append({**a, "status": "submitted"})
        except Exception as e:
            print(f"  ! sell {sym} failed: {e}", file=sys.stderr)
            done.append({**a, "status": f"failed: {e}"})

    if sells:
        time.sleep(8)  # let market sells fill before spending the cash

    cash = float(tc.get_account().cash)
    equity = float(tc.get_account().equity)
    spendable = max(0.0, cash - CASH_BUFFER * equity)
    wanted = sum(a["value"] for a in buys)
    scale = min(1.0, spendable / wanted) if wanted else 1.0
    if scale < 1:
        print(f"  Only ${spendable:,.0f} to spend for ${wanted:,.0f} of buys — scaling to {scale:.0%}")

    for a in buys:
        sym, amount = a["symbol"], round(a["value"] * scale, 2)
        if amount < MIN_ORDER:
            continue
        try:
            asset = tc.get_asset(to_alpaca(sym))
            if not asset.tradable:
                raise RuntimeError("not tradable on Alpaca")
            if asset.fractionable:
                req = MarketOrderRequest(symbol=to_alpaca(sym), notional=amount, side=OrderSide.BUY,
                                         time_in_force=TimeInForce.DAY, client_order_id=order_id(a["reason"], sym))
            else:
                price = holdings.get(sym, {}).get("price") or a.get("price")
                qty = math.floor(amount / price) if price else 0
                if qty <= 0:
                    continue
                req = MarketOrderRequest(symbol=to_alpaca(sym), qty=qty, side=OrderSide.BUY,
                                         time_in_force=TimeInForce.DAY, client_order_id=order_id(a["reason"], sym))
            tc.submit_order(req)
            done.append({**a, "value": amount, "status": "submitted"})
        except Exception as e:
            print(f"  ! buy {sym} failed: {e}", file=sys.stderr)
            done.append({**a, "value": amount, "status": f"failed: {e}"})
    return done


# ── Snapshot for the website ─────────────────────────────────────────────────

def reason_of(order):
    cid = order.client_order_id or ""
    if cid.startswith("bp-"):
        code = cid.split("-")[1]
        return REASONS.get(code, code)
    side = str(getattr(order.side, "value", order.side))
    return "Sold the whole position" if side == "sell" else "Bought"


def closes(ticker, start):
    """{date: close} from yfinance; today's entry is the live price while the market is open."""
    try:
        import yfinance as yf
        hist = yf.Ticker(ticker).history(start=start.isoformat(), auto_adjust=True)
        return {d.date().isoformat(): float(c) for d, c in hist["Close"].items() if c == c}
    except Exception as e:
        print(f"  (no {ticker} benchmark: {e})", file=sys.stderr)
        return {}


def as_of(series, day):
    """Latest value on or before `day` (markets close on different days), else None."""
    days = [d for d in series if d <= day]
    return series[max(days)] if days else None


def price_at(ticker, when):
    """Price in the hourly bar holding `when` (a UTC datetime), else None."""
    try:
        import yfinance as yf
        d = when.date()
        hist = yf.Ticker(ticker).history(start=d.isoformat(), end=(d + dt.timedelta(days=1)).isoformat(),
                                         interval="1h", auto_adjust=True)
        bars = [(t, float(c)) for t, c in hist["Close"].items() if t <= when and c == c]
        return bars[-1][1] if bars else None
    except Exception as e:
        print(f"  (no {ticker} price at {when}: {e})", file=sys.stderr)
        return None


def benchmarks(start, first_trade):
    """
    {key: (base, {date: close})} in USD: base is the price when the bot made its first trade, so
    both start from the same moment. VWCE trades in EUR on Xetra: converted at EUR/USD.
    """
    out = {}
    spy = closes("SPY", start)
    if spy:
        out["spy"] = (price_at("SPY", first_trade), spy)
    vwce, eurusd = closes("VWCE.DE", start), closes("EURUSD=X", start)
    if vwce and eurusd:
        v, fx = price_at("VWCE.DE", first_trade), price_at("EURUSD=X", first_trade)
        out["vwce"] = (v * fx if v and fx else None,
                       {d: c * r for d, c in vwce.items() if (r := as_of(eurusd, d))})
    return out


def status_of(r):
    """pick: bought and still a pick · hold: kept, not added to · selling: on its way out"""
    if not r:
        return "selling"
    if r.get("tier") == 0:
        return "pick"
    if still_safe(r) and r.get("margin_of_safety") is not None and r["margin_of_safety"] >= SELL_MOS * 100:
        return "hold"
    return "selling"


def snapshot(tc, scan, weights, last_run):
    from alpaca.trading.requests import GetOrdersRequest, GetPortfolioHistoryRequest
    from alpaca.trading.enums import QueryOrderStatus

    acct = tc.get_account()
    equity, cash = float(acct.equity), float(acct.cash)
    by_sym = {r["symbol"]: r for r in scan["results"]}

    orders = tc.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, limit=500))   # newest first
    filled = sorted((o for o in orders if o.filled_at and float(o.filled_qty or 0) > 0), key=lambda o: o.filled_at)
    trades = [{
        "time": o.filled_at.isoformat(),
        "symbol": from_alpaca(o.symbol),
        "name": by_sym.get(from_alpaca(o.symbol), {}).get("name", from_alpaca(o.symbol)),
        "side": str(getattr(o.side, "value", o.side)),
        "qty": float(o.filled_qty),
        "price": float(o.filled_avg_price or 0),
        "amount": round(float(o.filled_qty) * float(o.filled_avg_price or 0), 2),
        "reason": reason_of(o),
    } for o in filled]
    start_date = dt.date.fromisoformat(trades[0]["time"][:10]) if trades else dt.datetime.now(dt.UTC).date()

    # Equity history (daily) from the start of trading, with SPY scaled to the same start
    history = []
    try:
        ph = tc.get_portfolio_history(GetPortfolioHistoryRequest(period="1A", timeframe="1D"))
        # Alpaca stamps a day's close at 20:00 New York time (01:00 UTC the next day)
        points = [(dt.datetime.fromtimestamp(ts, NY).date(), float(eq))
                  for ts, eq in zip(ph.timestamp, ph.equity) if eq]
        # Start from the last close before the first trade: that's the money the bot started with
        before = [p for p in points if p[0] < start_date]
        first = before[-1][0] if before else start_date
        history = [{"date": d.isoformat(), "equity": round(eq, 2)} for d, eq in points if d >= first]
    except Exception as e:
        print(f"  (no portfolio history: {e})", file=sys.stderr)
    today = dt.datetime.now(NY).date().isoformat()
    if history and history[-1]["date"] == today:
        history[-1]["equity"] = round(equity, 2)     # live value, not an earlier stamp
    else:
        history.append({"date": today, "equity": round(equity, 2)})

    start_equity = history[0]["equity"] if trades else equity
    # Each index bought with the same starting money at the moment of the bot's first trade
    first = dt.datetime.fromisoformat(trades[0]["time"]) if trades else None
    bench = benchmarks(start_date - dt.timedelta(days=7), first) if trades else {}
    for key, (base, series) in bench.items():
        base = base or as_of(series, start_date.isoformat())
        for h in history:
            v = as_of(series, h["date"]) if h["date"] >= start_date.isoformat() else None
            h[key] = round(start_equity * v / base, 2) if v and base else start_equity

    positions = []
    for sym, h in sorted(holdings_of(tc).items(), key=lambda kv: -kv[1]["value"]):
        r = by_sym.get(sym, {})
        positions.append({
            "symbol": sym, "name": r.get("name", sym),
            "qty": h["qty"], "avg_entry": h["avg_entry"], "price": h["price"],
            "value": round(h["value"], 2), "pl": round(h["pl"], 2), "pl_pct": round(h["pl_pct"], 2),
            "weight": round(h["value"] / equity * 100, 2) if equity else 0,
            "target_weight": round(weights.get(sym, 0) * 100, 2) if sym in weights else None,
            "discount": r.get("margin_of_safety"), "fair_value": r.get("fair_value"),
            "status": status_of(r),
        })

    return {
        "generated_at": dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z"),
        "scan_generated_at": scan["generated_at"],
        "account": {
            "equity": round(equity, 2), "cash": round(cash, 2),
            "start_equity": round(start_equity, 2), "start_date": start_date.isoformat() if trades else None,
            "pl": round(equity - start_equity, 2),
            "pl_pct": round((equity / start_equity - 1) * 100, 2) if start_equity else 0,
            **{f"{k}_pl_pct": round((history[-1][k] / start_equity - 1) * 100, 2)
               if history and history[-1].get(k) else None for k in ("spy", "vwce")},
        },
        "positions": positions,
        "trades": trades[-300:],
        "history": history,
        "last_run": last_run,
        "rules": {"sell_mos": SELL_MOS, "max_weight": MAX_WEIGHT, "cash_buffer": CASH_BUFFER,
                  "rebalance_band": REBALANCE_BAND, "buy_mos": scan["model"]["mos_threshold"]},
    }


# ── Main ─────────────────────────────────────────────────────────────────────

def print_plan(actions, weights, equity):
    print(f"\n  Account ${equity:,.0f}. Targets: " +
          ", ".join(f"{s} {w:.1%}" for s, w in sorted(weights.items(), key=lambda kv: -kv[1])))
    print(f"  Invested at target: {sum(weights.values()):.1%}  (cash {1 - sum(weights.values()):.1%})")
    if not actions:
        print("  No trades needed.")
    for a in actions:
        what = "all" if a["all"] else f"${a['value']:,.0f}"
        print(f"  {a['side'].upper():4} {a['symbol']:6} {what:>10}  {REASONS[a['reason']]}")


def main():
    load_env()
    ap = argparse.ArgumentParser(description="Bavni Pari paper-trading bot")
    ap.add_argument("--simulate", action="store_true", help="No account needed: print the plan for $100k cash")
    ap.add_argument("--snapshot-only", action="store_true", help="Don't trade, just update portfolio.json")
    ap.add_argument("--output", default=os.path.join(DATA, "portfolio.json"))
    args = ap.parse_args()

    scan = load_scan()
    print(f"  Scan from {scan['generated_at']} ({scan['run_type']}): "
          f"{sum(r['tier'] == 0 for r in scan['results'])} undervalued & safe")

    if args.simulate:
        actions, weights = plan(scan, SIM_EQUITY, {})
        print_plan(actions, weights, SIM_EQUITY)
        return

    tc = client()
    clock = tc.get_clock()
    equity = float(tc.get_account().equity)
    holdings = holdings_of(tc)
    actions, weights = plan(scan, equity, holdings)
    print_plan(actions, weights, equity)

    run = {"time": dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z"),
           "market_open": bool(clock.is_open), "actions": [], "note": ""}
    if args.snapshot_only:
        run["note"] = "Snapshot only, no trading."
    elif not clock.is_open:
        run["note"] = "The US market was closed, so the bot didn't trade."
        print("  Market closed — not trading.")
    else:
        # Clear any of our orders still open from an earlier run before placing new ones
        from alpaca.trading.requests import GetOrdersRequest
        from alpaca.trading.enums import QueryOrderStatus
        for o in tc.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN)):
            if (o.client_order_id or "").startswith("bp-"):
                tc.cancel_order_by_id(o.id)
        done = execute(tc, actions, holdings)
        run["actions"] = [{"symbol": a["symbol"], "side": a["side"], "amount": round(a["value"], 2),
                           "all": a["all"], "reason": REASONS[a["reason"]], "status": a["status"]} for a in done]
        n = len(done)
        run["note"] = f"Placed {n} {'order' if n == 1 else 'orders'}." if n else "Nothing needed changing."
        time.sleep(5 if done else 0)

    snap = snapshot(tc, scan, weights, run)
    with open(args.output, "w") as fh:
        json.dump(snap, fh, indent=1)
    a = snap["account"]
    print(f"\n  Equity ${a['equity']:,.2f}  cash ${a['cash']:,.2f}  P/L {a['pl_pct']:+.2f}%  → {args.output}")
    if any(str(x["status"]).startswith("failed") for x in run["actions"]):
        sys.exit(1)   # let the retry job have another go


if __name__ == "__main__":
    main()
