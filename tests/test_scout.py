import json
import os
import sys

import openpyxl
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import scout  # noqa: E402

CFG = json.load(open(os.path.join(os.path.dirname(scout.__file__), "config.json")))


def bars_from(closes, spread=1.0):
    return [{"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "high": c + spread, "low": c - spread, "close": c}
            for i, c in enumerate(closes)]


def test_sma_and_rsi_extremes():
    assert scout.sma([1, 2, 3, 4], 2) == 3.5
    assert scout.sma([1], 2) is None
    assert scout.rsi(list(range(1, 40))) == 100.0          # only gains
    assert scout.rsi(list(range(40, 1, -1))) == pytest.approx(0.0)  # only losses


def test_atr_constant_range():
    assert scout.atr(bars_from([100.0] * 30, spread=2.0)) == pytest.approx(4.0)


def test_swing_low_found():
    closes = [100.0] * 30 + [90.0] + [100.0] * 30
    lows = scout.swing_lows(bars_from(closes))
    assert [v for _, v in lows] == [89.0]


def test_entry_levels_use_supports_and_stay_below_price():
    e1, b1, e2, b2 = scout.entry_levels(100, 2, s20=98.5, s50=95, s200=80, lows=[("2026-11-01", 96.2)])
    assert (e1, b1) == (98.5, "SMA20")
    assert e2 == 96.2 and b2.startswith("swing low")  # 0.5 ATR under entry 1, within 3 ATR
    e1, b1, e2, b2 = scout.entry_levels(100, 2, s20=None, s50=None, s200=None, lows=[])
    assert (e1, e2) == (98.0, 96.0)
    assert b1 == "price - 1 ATR"


def test_score_excludes_downtrends_and_deep_losers():
    sig = {"trend": "down", "rsi14": 45, "off_high": -0.1}
    assert scout.score(sig, 0.05, owned=True, deep_loss=False)[0] is None
    sig["trend"] = "mixed"
    assert scout.score(sig, 0.05, owned=True, deep_loss=True)[0] is None
    sig["trend"] = "up"
    s, _ = scout.score(sig, 0.05, owned=False, deep_loss=False)
    assert s == 30 + 20 + 10 + 20 + 5


def cand(t, score, e1, e2, sector, fx=1.0):
    return {"ticker": t, "score": score, "entry1": e1, "entry2": e2, "entry1_basis": "a", "entry2_basis": "b",
            "sector": sector, "currency": "USD", "fx": fx}


@pytest.mark.parametrize("fee", [0, 20])
def test_allocation_respects_budget_and_caps(fee):
    cfg = {**CFG, "max_position_weight": 0.15, "max_sector_weight": 0.30, "fee_per_order_usd": fee,
           "max_fee_drag": 0.05}
    cands = [cand("AAA", 80, 100, 95, "S1"), cand("BBB", 60, 50, 48, "S2"), cand("CCC", 40, 400, 380, "S1")]
    total_after = 10000
    pos_mv, sec_mv = {"AAA": 1200}, {"S1": 2500}
    orders, left = scout.allocate(cands, 2000, total_after, dict(pos_mv), dict(sec_mv), cfg)
    spent = sum(o["cost_usd"] + o["fee_usd"] for o in orders)
    assert spent + left == pytest.approx(2000)
    assert all(o["fee_usd"] == fee for o in orders)
    assert all(o["cost_usd"] >= scout.min_order_size(cfg) for o in orders)
    assert left >= 0
    for t in ("AAA", "BBB", "CCC"):
        assert pos_mv.get(t, 0) + sum(o["cost_usd"] for o in orders if o["ticker"] == t) <= 1500 + 1e-6
    assert sec_mv["S1"] + sum(o["cost_usd"] for o in orders if o["sector"] == "S1") <= 3000 + 1e-6
    assert all(float(o["shares"]).is_integer() and o["shares"] > 0 for o in orders)


def test_load_positions_parses_broker_export(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Instrument", "Currency", "Quantity", "Current price", "Market value (USD)",
               "Original value (USD)", "Symbol"])
    ws.append(["EUR (1)", None, None, None, 0, 100, None])  # subtotal row, skipped
    ws.append(["Siemens Energy AG", "EUR", 2, 100.0, 230.0, 250.0, "ENR:xetr"])
    ws.append(["Apple Inc.", "USD", 1, 300.0, 300.0, 250.0, "AAPL:xnas"])
    path = tmp_path / "p.xlsx"
    wb.save(path)
    pos = scout.load_positions(str(path), {"AAPL": "Consumer Tech"})
    assert [p["ticker"] for p in pos] == ["ENR", "AAPL"]
    assert pos[0]["fx_to_usd"] == pytest.approx(1.15)
    assert pos[1]["sector"] == "Consumer Tech" and pos[0]["sector"] == "Other"


def test_end_to_end(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Instrument", "Currency", "Quantity", "Current price", "Market value (USD)",
               "Original value (USD)", "Symbol"])
    ws.append(["Apple Inc.", "USD", 10, 300.0, 3000.0, 2000.0, "AAPL:xnas"])
    ws.append(["Coca-Cola", "USD", 30, 100.0, 3000.0, 2500.0, "KO:xnys"])
    pos = tmp_path / "p.xlsx"
    wb.save(pos)
    data = tmp_path / "data"
    data.mkdir()
    rising = [100 + i * 0.5 + (3 if i % 10 < 5 else -3) for i in range(260)]
    for t in ("AAPL", "KO", "JPM"):
        with open(data / f"{t}.csv", "w") as f:
            f.write("date,high,low,close\n")
            for b in bars_from(rising):
                f.write(f"{b['date']},{b['high']},{b['low']},{b['close']}\n")
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({**CFG, "watchlist": {"JPM": "Financials"}}))
    out = tmp_path / "out"
    assert scout.main(["analyze", "--positions", str(pos), "--config", str(cfg), "--data", str(data),
                       "--out", str(out), "--budget", "2000"]) == 0
    plan = json.load(open(out / "plan.json"))
    assert plan["orders"], "expected at least one order"
    assert sum(o["cost_usd"] for o in plan["orders"]) <= 2000 + 1e-6
    assert (out / "plan.md").read_text().startswith("# Entry plan")


def test_fee_drops_weakest_picks_rather_than_placing_small_orders():
    cfg = {**CFG, "max_picks": 5, "fee_per_order_usd": 20, "max_fee_drag": 0.05, "max_position_weight": 1,
           "max_sector_weight": 1}
    cands = [cand(t, 50, 40, 38, f"S{t}") for t in "ABCDE"]  # 2000/5 = 400 < 400 floor + 20 fee
    orders, left = scout.allocate(cands, 2000, 10000, {}, {}, cfg)
    assert len({o["ticker"] for o in orders}) == 4
    assert all(o["cost_usd"] >= 400 for o in orders)
    assert sum(o["cost_usd"] + o["fee_usd"] for o in orders) + left == pytest.approx(2000)
