# portfolio-scout

Proposes limit-order entry levels for adding new cash to an existing stock portfolio.

```
 positions.xlsx ──► scout.py symbols ──► market-data-fetcher agents (parallel, Twelve Data / FMP)
                                              │ data/<SYMBOL>.csv
                                              ▼
                     scout.py analyze ──► out/plan.md, out/plan.json ──► catalyst-checker agent
                                                                           (earnings dates, news)
```

- `scout.py`: the deterministic core. It reads the broker export, computes trend, RSI, ATR,
  supports and two entry levels per symbol, scores them, and splits the budget, after a per-order broker fee, in whole shares
  under a per-position and a per-sector cap (checked as if every order fills).
- `.claude/skills/scout`: the `/scout` workflow that runs the agents and the core in order.
- `.claude/agents`: the price fetcher and the catalyst checker.
- `sim/`: `python3 sim/build.py --positions <xlsx>` builds an interactive Monte Carlo page projecting the
  portfolio with the plan to 2030 (`sim/index.html`, git-ignored because it holds your positions).
- `config.json`: budget, caps, number of picks, the watchlist of non-held candidates, sector tags.

## Use

In Claude Code, from this folder: `/scout` with the path to your positions export.

Without agents, if you already have `data/<SYMBOL>.csv` files (`date,high,low,close`):

```bash
python3 scout.py analyze --positions Positions.xlsx --budget 2000
```

Tests: `python3 -m pytest -q`.

A rules-based screen, not financial advice. It never places orders.
