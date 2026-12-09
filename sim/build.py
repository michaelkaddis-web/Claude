"""Build sim/index.html: the 2030 Monte Carlo page for the current plan.

    python3 sim/build.py --positions Positions.xlsx   (after scout.py analyze has written out/plan.json)

Embeds holdings, the plan's orders and each symbol's de-meaned daily log returns (on the US trading
calendar) into sim/template.html. The output holds your positions, so it is git-ignored.
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import scout  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--positions", required=True)
    ap.add_argument("--data", default="data")
    ap.add_argument("--plan", default="out/plan.json")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(HERE), "config.json"))
    ap.add_argument("--calendar", default="AAPL", help="symbol whose dates define the trading calendar")
    a = ap.parse_args()
    cfg = json.load(open(a.config))
    pos = scout.load_positions(a.positions, cfg["sectors"])
    plan = json.load(open(a.plan))
    held = {p["ticker"]: p for p in pos}
    tickers = list(held) + [o["ticker"] for o in plan["orders"] if o["ticker"] not in held]
    bars = {t: scout.load_bars(os.path.join(a.data, f"{t}.csv")) for t in tickers}
    dates = [b["date"] for b in scout.load_bars(os.path.join(a.data, f"{a.calendar}.csv"))]
    assets = []
    for t in tickers:
        p = held.get(t)
        close = {b["date"]: b["close"] for b in bars[t]}
        rets = [math.log(close[d1] / close[d0]) if d0 in close and d1 in close else None
                for d0, d1 in zip(dates, dates[1:])]
        valid = [r for r in rets if r is not None]
        m = sum(valid) / len(valid)
        o = [x for x in plan["orders"] if x["ticker"] == t]
        fx = p["fx_to_usd"] if p else 1.0
        if len(o) > 1:
            sys.exit(f"{t}: the simulator models one order per stock")
        assets.append({
            "t": t, "qty": p["qty"] if p else 0, "px": round(bars[t][-1]["close"] * fx, 4),
            "add": o[0]["shares"] if o else 0, "limit": round(o[0]["limit"] * fx, 4) if o else None,
            "r": [None if r is None else round(r - m, 5) for r in rets]})
    data = {"asOf": plan["as_of"], "budget": plan["budget_usd"], "fee": cfg.get("fee_per_order_usd", 0),
            "unspent": round(plan["unspent_usd"], 2),
            "orders": [{k: o[k] for k in ("ticker", "shares", "limit", "cost_usd", "fee_usd", "fill_chance")}
                       for o in plan["orders"]],
            "assets": assets}
    html = open(os.path.join(HERE, "template.html")).read().replace("__DATA__", json.dumps(data, separators=(",", ":")))
    with open(os.path.join(HERE, "index.html"), "w") as f:
        f.write(html)
    print(f"wrote sim/index.html: {len(assets)} assets, {len(dates) - 1} days of returns")


if __name__ == "__main__":
    main()
