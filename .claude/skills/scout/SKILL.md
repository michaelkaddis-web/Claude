---
name: scout
description: Scan the market and propose limit-order entry levels for adding new cash to an existing stock portfolio from a broker positions export (.xlsx). Use when the user asks where or at what price to add money to their portfolio, or asks to run portfolio-scout.
---

# portfolio-scout

Inputs: the positions export (.xlsx) and a budget in USD (default from `config.json`).
Run everything from the portfolio-scout folder.

1. **Universe.** `python3 scout.py symbols --positions <xlsx>` lists the holdings plus the
   `watchlist` in `config.json`. Read the positions so you know which holdings are not USD
   (pass their exchange, e.g. Xetra `XETR`, to the fetcher).
2. **Prices.** Split the symbols into batches of about 7 and run one `market-data-fetcher`
   subagent per batch, in parallel, each writing `data/<SYMBOL>.csv`. Wait for all of them.
   Re-run a fetcher only for symbols that failed.
3. **Analyse.** `python3 scout.py analyze --positions <xlsx> --budget <usd>` writes
   `out/plan.md` and `out/plan.json`. Do not edit the numbers it produces.
4. **Catalysts.** Run one `catalyst-checker` subagent on the tickers in `out/plan.json` `orders`.
5. **Report.** Give the user the orders table from `out/plan.md`, the catalyst flags next to the
   orders they affect, what was excluded and why, and any data gaps. If an order's stock reports
   earnings before its limit is likely to fill, say so and suggest waiting until after the report
   or using only tranche 1. Close with: rules-based screen, not financial advice; the user places
   any orders themselves.

Never place orders or contact a broker. Never invent a price: a symbol without data is reported as missing.
