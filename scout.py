"""portfolio-scout: propose limit-order entry levels for new cash, from a broker positions export.

Deterministic core. The agent layer (.claude/) fetches prices into data/<SYMBOL>.csv
(header: date,high,low,close) and checks catalysts; this file does the maths.

    python3 scout.py symbols  --positions Positions.xlsx [--config config.json]
    python3 scout.py analyze  --positions Positions.xlsx [--budget 2000] [--data data] [--out out]
"""
import argparse
import csv
import json
import math
import os
import sys
import warnings
from datetime import date

import openpyxl

warnings.filterwarnings("ignore", module="openpyxl")  # broker exports carry Excel extensions openpyxl drops


# ---------- portfolio ----------

def load_positions(path, sector_map):
    """Read the broker export: one row per open position on the sheet with an 'Instrument' header."""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheet_sectors = {}
    positions = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        for i, row in enumerate(rows):
            if not row or "Instrument" not in row:
                continue
            col = {name: j for j, name in enumerate(row) if name}
            if "Ticker" in col and "Sector" in col:  # a user-maintained sector table
                for r in rows[i + 1:]:
                    if r[col["Ticker"]] and r[col["Sector"]]:
                        sheet_sectors[str(r[col["Ticker"]])] = str(r[col["Sector"]])
                break
            if "Symbol" not in col or "Quantity" not in col:
                break
            for r in rows[i + 1:]:
                qty = r[col["Quantity"]]
                if not isinstance(qty, (int, float)) or not r[col["Symbol"]]:
                    continue  # currency subtotal rows
                ticker = str(r[col["Symbol"]]).split(":")[0].upper()
                price = float(r[col["Current price"]])
                mv_usd = float(r[col["Market value (USD)"]])
                positions.append({
                    "ticker": ticker,
                    "name": r[col["Instrument"]],
                    "currency": r[col["Currency"]],
                    "qty": float(qty),
                    "price": price,
                    "mv_usd": mv_usd,
                    "cost_usd": float(r[col["Original value (USD)"]]),
                    "fx_to_usd": mv_usd / (qty * price) if qty and price else 1.0,
                })
            break
    if not positions:
        sys.exit(f"no positions found in {path}")
    for p in positions:
        p["sector"] = sheet_sectors.get(p["ticker"]) or sector_map.get(p["ticker"], "Other")
    return positions


# ---------- indicators ----------

def load_bars(path):
    with open(path, newline="") as f:
        bars = [{"date": r["date"][:10], "high": float(r["high"]), "low": float(r["low"]),
                 "close": float(r["close"])} for r in csv.DictReader(f)]
    bars.sort(key=lambda b: b["date"])
    return bars


def sma(values, n):
    return sum(values[-n:]) / n if len(values) >= n else None


def rsi(closes, n=14):
    """Wilder's RSI."""
    if len(closes) <= n:
        return None
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(bars, n=14):
    """Wilder's average true range."""
    if len(bars) <= n:
        return None
    trs = [max(b["high"] - b["low"], abs(b["high"] - p["close"]), abs(b["low"] - p["close"]))
           for p, b in zip(bars, bars[1:])]
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def swing_lows(bars, k=5, lookback=120):
    """Confirmed pivot lows in the last `lookback` bars: strictly below the k bars before, not above the k after."""
    start = max(k, len(bars) - lookback)
    return [(bars[i]["date"], bars[i]["low"]) for i in range(start, len(bars) - k)
            if bars[i]["low"] < min(b["low"] for b in bars[i - k:i])
            and bars[i]["low"] <= min(b["low"] for b in bars[i + 1:i + k + 1])]


def analyze_symbol(bars):
    closes = [b["close"] for b in bars]
    price = closes[-1]
    s20, s50, s200 = sma(closes, 20), sma(closes, 50), sma(closes, 200)
    a = atr(bars)
    year = bars[-252:]
    hi52 = max(b["high"] for b in year)
    lo52 = min(b["low"] for b in year)
    if s200 is None or s50 is None:
        trend = "unknown"
    elif price > s200 and s50 > s200:
        trend = "up"
    elif price < s200 and s50 < s200:
        trend = "down"
    else:
        trend = "mixed"
    e1, e1_basis, e2, e2_basis = entry_levels(price, a, s20, s50, s200, swing_lows(bars))
    return {
        "as_of": bars[-1]["date"], "price": price, "sma20": s20, "sma50": s50, "sma200": s200,
        "rsi14": rsi(closes), "atr14": a, "high52": hi52, "low52": lo52,
        "off_high": price / hi52 - 1, "trend": trend,
        "entry1": e1, "entry1_basis": e1_basis, "entry2": e2, "entry2_basis": e2_basis,
        "fill1": fill_chance(bars, e1), "fill2": fill_chance(bars, e2),
    }


def fill_chance(bars, level, horizon=20, lookback=252):
    """Share of past start days (last year) on which the price dipped at least as far below that day's
    close as `level` is below today's, within the next `horizon` trading days."""
    depth = level / bars[-1]["close"] - 1
    hist = bars[-lookback:]
    starts = range(len(hist) - horizon)
    if not starts:
        return None
    hits = sum(min(b["low"] for b in hist[t + 1:t + 1 + horizon]) / hist[t]["close"] - 1 <= depth for t in starts)
    return hits / len(starts)


def daily_returns(bars):
    return {b["date"]: b["close"] / p["close"] - 1 for p, b in zip(bars, bars[1:])}


def correlation(xs, ys):
    n = len(xs)
    if n < 20:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return sxy / (sx * sy) if sx and sy else None


def corr_with_portfolio(ticker, returns, weights, days=120):
    """Correlation of a symbol's daily returns with the value-weighted rest of the portfolio
    (the symbol itself left out), over the last `days` dates every series shares."""
    others = {t: w for t, w in weights.items() if t != ticker and t in returns and w > 0}
    if ticker not in returns or not others:
        return None
    dates = set(returns[ticker])
    for t in others:
        dates &= set(returns[t])
    dates = sorted(dates)[-days:]
    total = sum(others.values())
    port = [sum(w * returns[t][d] for t, w in others.items()) / total for d in dates]
    return correlation([returns[ticker][d] for d in dates], port)


def entry_levels(price, a, s20, s50, s200, lows):
    """Two limit levels below the price, anchored on real supports where one is near enough.

    Entry 1: highest support within 1.5 ATR below the price, else price - 1 ATR.
    Entry 2: next support at least 0.5 ATR under entry 1 and within 3 ATR of the price,
             else entry 1 - 1 ATR.
    """
    supports = [(v, name) for v, name in ((s20, "SMA20"), (s50, "SMA50"), (s200, "SMA200")) if v]
    supports += [(v, f"swing low {d}") for d, v in lows]
    supports = sorted((s for s in supports if price - 3 * a <= s[0] < price * 0.995), reverse=True)
    near = [s for s in supports if s[0] >= price - 1.5 * a]
    e1, b1 = near[0] if near else (price - a, "price - 1 ATR")
    deeper = [s for s in supports if s[0] <= e1 - 0.5 * a]
    e2, b2 = deeper[0] if deeper else (e1 - a, "entry 1 - 1 ATR")
    return round(e1, 2), b1, round(e2, 2), b2


# ---------- scoring and allocation ----------

def score(sig, sector_weight, owned, deep_loss):
    """0-100 attractiveness for adding now. Returns (score, reasons) or (None, reason) when excluded."""
    if sig["trend"] == "down":
        return None, "downtrend (below falling 200-day average): no averaging down"
    if deep_loss and sig["trend"] != "up":
        return None, "held at a deep loss and not in an uptrend: review the thesis first"
    s, why = 0, []
    s += {"up": 30, "mixed": 10, "unknown": 5}[sig["trend"]]
    why.append(f"trend {sig['trend']}")
    r = sig["rsi14"]
    if r is not None:
        if 35 <= r <= 55:
            s += 20; why.append(f"RSI {r:.0f} (cooled off)")
        elif 55 < r <= 65:
            s += 10; why.append(f"RSI {r:.0f}")
        elif r > 70:
            s -= 10; why.append(f"RSI {r:.0f} (stretched)")
        else:
            s += 5; why.append(f"RSI {r:.0f}")
    if -0.20 <= sig["off_high"] <= -0.05:
        s += 10; why.append(f"{-sig['off_high']:.0%} below 52w high")
    # diversification: half from the sector label, half from how the stock actually moves vs the portfolio
    if sector_weight < 0.10:
        s += 10; why.append(f"sector at {sector_weight:.0%}")
    elif sector_weight < 0.20:
        s += 5; why.append(f"sector at {sector_weight:.0%}")
    c = sig.get("corr")
    if c is not None:
        if c < 0.3:
            s += 10; why.append(f"low correlation {c:.2f} with portfolio")
        elif c < 0.5:
            s += 5; why.append(f"correlation {c:.2f}")
        else:
            why.append(f"high correlation {c:.2f}")
    if not owned:
        s += 5; why.append("new name")
    return s, "; ".join(why)


def min_order_size(cfg):
    """Smallest order worth placing: the configured floor, or the size at which the broker fee
    stays within max_fee_drag of the order, whichever is larger."""
    fee = cfg.get("fee_per_order_usd", 0)
    return max(cfg["min_order_usd"], fee / cfg.get("max_fee_drag", 1) if fee else 0)


def allocate(cands, budget, total_after, pos_mv, sec_mv, cfg):
    """Split the budget over the top candidates, in whole shares (unless fractional), one or two tranches
    each, paying the broker fee per order out of the budget, and keeping every position and sector under
    its cap even if all orders fill. Returns (orders, unspent cash)."""
    cap_p = cfg["max_position_weight"] * total_after
    cap_s = cfg["max_sector_weight"] * total_after
    split = cfg["tranche_split"]
    frac = cfg["fractional_shares"]
    fee = cfg.get("fee_per_order_usd", 0)
    floor_usd = min_order_size(cfg)
    # a pick needs a positive score and a real daily range (a flat series gives no stop distance)
    picks = sorted((c for c in cands if c["score"] > 0 and (c.get("atr14") or 0) > 0),
                   key=lambda c: -c["score"])[: cfg["max_picks"]]
    # fewer, larger orders: drop the weakest pick while its share of the budget can't pay for a full-size order
    while len(picks) > 1 and budget * picks[-1]["score"] / sum(c["score"] for c in picks) < floor_usd + fee:
        picks.pop()
    total_score = sum(c["score"] for c in picks) or 1
    left = budget
    orders = []
    # risk cap (fixed-fractional sizing with an ATR stop): if the stop is hit, the loss on this stock,
    # buy and sell fees included, stays within risk_per_stock_pct of the account
    k = cfg.get("stop_atr_multiple", 2.0)
    risk_cap = cfg.get("risk_per_stock_pct", 100) / 100 * total_after
    bought = {}

    def stop_dist_usd(c):
        return k * c["atr14"] * c["fx"]

    def risk_shares_left(c, new_order):
        # every order on this stock costs a buy and a sell fee if the stop is hit
        n_orders = sum(o["ticker"] == c["ticker"] for o in orders) + (1 if new_order else 0)
        n = (risk_cap - 2 * fee * n_orders) / stop_dist_usd(c) - bought.get(c["ticker"], 0)
        return max(0, n if frac else math.floor(n + 1e-9))

    def room(c):
        return min(cap_p - pos_mv.get(c["ticker"], 0), cap_s - sec_mv.get(c["sector"], 0), left)

    def order_of(c, tranche):
        return next((o for o in orders if o["ticker"] == c["ticker"] and o["tranche"] == tranche), None)

    def buy(c, tranche, px_usd, usd):
        """Buy up to `usd` of shares; a new order also pays the fee and must reach the minimum size."""
        nonlocal left
        o = order_of(c, tranche)
        usd = min(usd, room(c), left - (0 if o else fee))
        n = math.floor(usd / px_usd * 1e4) / 1e4 if frac else math.floor(usd / px_usd)
        n = min(n, risk_shares_left(c, new_order=not o))
        cost = n * px_usd
        if n <= 0 or (not o and cost < floor_usd):
            return 0
        left -= cost + (0 if o else fee)
        bought[c["ticker"]] = bought.get(c["ticker"], 0) + n
        pos_mv[c["ticker"]] = pos_mv.get(c["ticker"], 0) + cost
        sec_mv[c["sector"]] = sec_mv.get(c["sector"], 0) + cost
        if o:
            o["shares"] += n; o["cost_usd"] += cost
        else:
            orders.append({"ticker": c["ticker"], "sector": c["sector"], "currency": c["currency"],
                           "tranche": tranche, "limit": c[f"entry{tranche}"], "shares": n, "cost_usd": cost,
                           "fee_usd": fee, "basis": c[f"entry{tranche}_basis"]})
        return cost

    for c in picks:
        target = min(budget * c["score"] / total_score, room(c))
        if target < floor_usd + fee:
            continue
        # a second tranche only when both halves are still worth their fee
        if min(target * w for w in split) >= floor_usd + fee:
            for t, w in zip((1, 2), split):
                buy(c, t, c[f"entry{t}"] * c["fx"], target * w - fee)
        else:
            buy(c, 1, c["entry1"] * c["fx"], target - fee)
    # whole shares leave change: hand it out one share per pick per round, best score first, at entry 1
    # (a pick with no order yet needs enough shares at once to reach the minimum order size)
    if not frac:
        progress = True
        while progress:
            progress = False
            for c in picks:
                px = c["entry1"] * c["fx"]
                usd = px if order_of(c, 1) else px * max(1, math.ceil(floor_usd / px))
                if buy(c, 1, px, usd):
                    progress = True
    by_ticker = {c["ticker"]: c for c in picks}
    for o in orders:
        c = by_ticker[o["ticker"]]
        o["stop"] = round(o["limit"] - k * c["atr14"], 2)
        o["risk_usd"] = o["shares"] * stop_dist_usd(c) + 2 * o["fee_usd"]
        o["fill_chance"] = c[f"fill{o['tranche']}"]
    return orders, left


# ---------- report ----------

def pct(x):
    return "n/a" if x is None else f"{x:.0%}"


def money(x, ccy="USD"):
    return f"{x:,.2f} {ccy}"


def render(positions, rows, orders, left, budget, total_before, cfg, as_of):
    invested = sum(o["cost_usd"] for o in orders)
    fees = sum(o.get("fee_usd", 0) for o in orders)
    total_after_fill = total_before + invested
    lines = [
        f"# Entry plan: add {money(budget)} to the portfolio",
        "",
        f"Prices as of {as_of}. Portfolio value {money(total_before)} across {len(positions)} positions. "
        f"Caps: {cfg['max_position_weight']:.0%} per position, {cfg['max_sector_weight']:.0%} per sector, "
        f"tested as if every order fills. Not financial advice: a rules-based screen to check before you trade.",
        "",
        "## Proposed limit orders",
        "",
        "| Ticker | Sector | Tranche | Limit | Shares | Cost (USD) | Fee (USD) | Fill chance (1 mo) "
        f"| Stop ({cfg.get('stop_atr_multiple', 2):g} ATR) | Loss at stop (USD) | Level from |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for o in sorted(orders, key=lambda o: (o["ticker"], o["tranche"])):
        sh = f"{o['shares']:g}"
        lines.append(f"| {o['ticker']} | {o['sector']} | {o['tranche']} | {o['limit']:,.2f} {o['currency']} | {sh} "
                     f"| {o['cost_usd']:,.2f} | {o.get('fee_usd', 0):,.2f} | {pct(o.get('fill_chance'))} "
                     f"| {o['stop']:,.2f} | {o['risk_usd']:,.2f} | {o['basis']} |")
    expected = sum(o["cost_usd"] * (o.get("fill_chance") or 0) for o in orders)
    fee_note = (f" Broker fee {money(cfg['fee_per_order_usd'])} per order, paid only when it fills; "
                f"orders are at least {money(min_order_size(cfg))} so the fee stays within "
                f"{cfg.get('max_fee_drag', 1):.0%} of each." if cfg.get("fee_per_order_usd") else "")
    lines += ["", f"If all fill: **{money(invested)} in shares + {money(fees)} in fees = {money(invested + fees)}**, "
              f"unspent: {money(left)}.{fee_note} "
              f"Weighted by fill chance, roughly {money(expected)} would be invested if the orders rest for a month. "
              "Fill chance: how often, over the past year, the stock dipped this far below its close within the "
              f"next 20 trading days. Stop: a review level {cfg.get('stop_atr_multiple', 2):g} average daily ranges "
              f"under the limit; the loss on the shares added here, if their stop is hit, fees included, is kept within "
              f"{cfg.get('risk_per_stock_pct', 100):g}% of the account (shares you already hold are not counted).", ""]

    by_sector = {}
    for p in positions:
        by_sector[p["sector"]] = by_sector.get(p["sector"], 0) + p["mv_usd"]
    after = dict(by_sector)
    for o in orders:
        after[o["sector"]] = after.get(o["sector"], 0) + o["cost_usd"]
    lines += ["## Sector weights", "", "| Sector | Now | If all orders fill |", "|---|---|---|"]
    for s in sorted(after, key=lambda s: -after[s]):
        lines.append(f"| {s} | {pct(by_sector.get(s, 0) / total_before)} | {pct(after[s] / total_after_fill)} |")

    lines += ["", "## Every symbol scanned", "",
              "| Ticker | Held | Price | Trend | RSI | Off 52w high | Corr. w/ portfolio | Entry 1 | Entry 2 | Score | Why |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (r["score"] is None, -(r["score"] or 0))):
        if "error" in r:
            lines.append(f"| {r['ticker']} | {'yes' if r['owned'] else ''} | | | | | | | | | {r['error']} |")
            continue
        rs = "" if r["rsi14"] is None else f"{r['rsi14']:.0f}"
        cr = "" if r.get("corr") is None else f"{r['corr']:.2f}"
        lines.append(f"| {r['ticker']} | {'yes' if r['owned'] else ''} | {r['price']:,.2f} | {r['trend']} | {rs} "
                     f"| {pct(r['off_high'])} | {cr} | {r['entry1']:,.2f} | {r['entry2']:,.2f} "
                     f"| {'excluded' if r['score'] is None else r['score']} | {r['why']} |")
    lines += ["", "## Method", "",
              "- Trend: price and 50-day average against the 200-day average (up / mixed / down).",
              "- Entry 1: the highest support (20/50/200-day average or a confirmed swing low) within 1.5 ATR below the price, "
              "else 1 ATR below. Entry 2: the next support at least 0.5 ATR lower, within 3 ATR, else 1 ATR under entry 1.",
              "- Score: trend, RSI cooling-off zone, pullback from the 52-week high, and diversification: half from "
              "how under-weight the sector is, half from the correlation of daily returns (last 120 days) with the rest "
              "of the portfolio. Downtrends, and deep-loss holdings not in an uptrend, are not added to.",
              "- Holdings are valued at the latest close (EUR at the export's exchange rate).",
              "- Budget split by score over the top picks, whole shares, capped per position and sector, and by a "
              "fixed-fractional risk limit with an ATR stop. Broker fees come out of the budget; a pick gets a second "
              "tranche only if both orders clear the minimum size."]
    return "\n".join(lines) + "\n"


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["symbols", "analyze"])
    ap.add_argument("--positions", required=True)
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))
    ap.add_argument("--data", default="data")
    ap.add_argument("--out", default="out")
    ap.add_argument("--budget", type=float)
    a = ap.parse_args(argv)
    with open(a.config) as f:
        cfg = json.load(f)
    positions = load_positions(a.positions, cfg.get("sectors", {}))
    held = {p["ticker"]: p for p in positions}
    universe = list(held) + [t for t in cfg.get("watchlist", {}) if t not in held]
    if a.command == "symbols":
        print("\n".join(universe))
        return 0

    budget = a.budget if a.budget is not None else cfg["budget_usd"]
    all_bars, errors = {}, {}
    for t in universe:
        try:
            bars = load_bars(os.path.join(a.data, f"{t}.csv"))
            if len(bars) < 60:
                raise ValueError(f"only {len(bars)} bars")
            all_bars[t] = bars
        except (OSError, ValueError, KeyError) as e:
            errors[t] = f"no usable data ({e})"
    # value holdings at the latest close (FX from the export), so weights reflect today, not the export date
    for p in positions:
        if p["ticker"] in all_bars:
            p["mv_usd"] = p["qty"] * all_bars[p["ticker"]][-1]["close"] * p["fx_to_usd"]
    total_before = sum(p["mv_usd"] for p in positions)
    total_after = total_before + budget
    pos_mv = {t: p["mv_usd"] for t, p in held.items()}
    sec_mv = {}
    for p in positions:
        sec_mv[p["sector"]] = sec_mv.get(p["sector"], 0) + p["mv_usd"]
    returns = {t: daily_returns(b) for t, b in all_bars.items()}

    rows, cands, dates = [], [], []
    for t in universe:
        p = held.get(t)
        base = {"ticker": t, "owned": bool(p), "score": None,
                "sector": p["sector"] if p else cfg["watchlist"][t],
                "currency": p["currency"] if p else "USD", "fx": p["fx_to_usd"] if p else 1.0}
        if t in errors:
            rows.append({**base, "error": errors[t]})
            continue
        sig = {**base, **analyze_symbol(all_bars[t]), "corr": corr_with_portfolio(t, returns, pos_mv)}
        dates.append(sig["as_of"])
        deep_loss = bool(p) and p["mv_usd"] / p["cost_usd"] - 1 <= -0.40
        sig["score"], sig["why"] = score(sig, sec_mv.get(sig["sector"], 0) / total_before, bool(p), deep_loss)
        if sig["score"] is not None and pos_mv.get(t, 0) >= cfg["max_position_weight"] * total_after:
            sig["score"], sig["why"] = None, "already at the position cap"
        if sig["score"] is not None and sec_mv.get(sig["sector"], 0) >= cfg["max_sector_weight"] * total_after:
            sig["score"], sig["why"] = None, "sector already at its cap"
        rows.append(sig)
        if sig["score"] is not None:
            cands.append(sig)

    if not dates:
        sys.exit(f"no price data in {a.data}/ (expected <SYMBOL>.csv with header date,high,low,close)")
    orders, left = allocate(cands, budget, total_after, dict(pos_mv), dict(sec_mv), cfg)
    as_of = max(dates)
    stale = sorted(r["ticker"] for r in rows if r.get("as_of") and r["as_of"] < as_of)
    os.makedirs(a.out, exist_ok=True)
    report = render(positions, rows, orders, left, budget, total_before, cfg, as_of)
    if stale:
        report += f"\nWarning: older data than {as_of} for {', '.join(stale)}.\n"
    short = sorted(t for t, b in all_bars.items() if len(b) < 252)
    if short:
        report += (f"\nWarning: less than a year of prices for {', '.join(short)}: no 200-day trend, "
                   "and their 52-week high and fill chance cover only the days available.\n")
    with open(os.path.join(a.out, "plan.md"), "w") as f:
        f.write(report)
    with open(os.path.join(a.out, "plan.json"), "w") as f:
        json.dump({"as_of": as_of, "generated": date.today().isoformat(), "budget_usd": budget,
                   "unspent_usd": left, "orders": orders,
                   "signals": [{k: v for k, v in r.items() if k != "fx"} for r in rows]}, f, indent=1)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
