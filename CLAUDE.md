# CLAUDE.md: permanent instructions for this repository

Personal retail algo trading app for Zerodha Kite Connect. It trades Indian intraday NSE equity (MIS) only. The owner is a single retail trader.

## Non-negotiable safety rules

- **Never place real orders.** Not during development, not in tests, not in scripts. Use `PaperBroker` or `VirtualBook`. Never set `ALGOTRADE_ALLOW_LIVE` and never switch `mode` to `live` unless the owner explicitly authorizes it in writing for that session.
- Paper mode stays the default. Don't weaken the live guard in `execution/kite_broker.py` (`_guard`) or the config check in `config.py`.
- Never commit or print secrets: `config.toml`, `.env`, `data/`, access tokens, API keys/secrets, Telegram tokens, `*.sqlite`.
- Scalping and intraday never hold overnight; swing and long-term may. No averaging, no pyramiding, one position per stock. Square-off must stay at least 5 minutes before Zerodha's 15:25 auto square-off.
- Every real position needs a verified **broker-side protective SL**. Exits modify that SL instead of placing a second sell order. Don't add code paths that place an exit while the SL is still live.
- Never raise trade quantity automatically. `max_test_quantity` is a hard cap.
- Don't claim profitability or a win rate without documented replay or paper results on **real** market data. Results from synthetic data must always be labelled synthetic.
- No HFT and no unnecessary infrastructure. Keep the single-process, single-event-loop design.

## Strategy changes

- Strategy rules are specified by the owner. Don't invent or change entry and exit logic without being asked. Optional ideas go in as **shadow variants** or **filters that are off by default**.
- Bump `STRATEGY_VERSION` (`strategies/mtf_adx/__init__.py`) when the rules of the real variant change. The version is stored with every journal row.
- Live, shadow and replay share `VariantRunner` (`strategies/mtf_adx/core.py`). Keep it that way, so replay tests what actually runs.
- Indicators use completed candles only. No look-ahead: replay must only use data complete at decision time, and ambiguous bars resolve against the trade.

## Working on the code

- Python 3.11+, stdlib plus `kiteconnect`. Tests: `pytest` (offline, ~2 s). TA-Lib is optional and only used as a test reference.
- Run the whole suite before committing. Add tests for every behaviour change, especially anything touching orders, stops, risk limits or persistence.
- `tests/mtf_fixtures.py` has hand-built indicator snapshots and a fake market view for state-machine tests. 2m candles are aligned to 09:15 (…09:59, 10:01…).
- Docs live in `docs/` (strategy, indicators, lifecycle, risk, config, testing, assumptions). Update them in the same change as the code.
- Times are IST (`algotrade/clock.py`). Use `FakeClock` in tests, and remember it can't go backwards.

## Commands

```bash
pytest -q
python -m algotrade login | run | status | report | replay --csv-dir DIR | replay --from D --to D
```
