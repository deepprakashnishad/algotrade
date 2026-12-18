# Research

| Folder | What | Status |
|---|---|---|
| [h1_late_morning](h1_late_morning/protocol.md) | Does a strong move since the open go on from 11:15 to 15:00 on unusually active days? | **Failed on 17 December 2026 and archived** ([result](h1_late_morning/result.md)). Not to be traded, tuned or run again |
| [opportunity_scanner](opportunity_scanner/results.md) | How likely is a big move until 15:00, without a direction? | **Archived on 17 December 2026** after the audit below |
| [opportunity_audit](opportunity_audit/protocol.md) | Is that scanner better than simple baselines on other stocks? | **No** ([results](opportunity_audit/results.md)). It met 2 of 6 criteria |

## H1: what the result means

- It missed 4 of its 7 criteria: the mean after current costs was +4.3 bp instead of at least +5, its lower bound was -6.6 instead of above 0, only 5 of 12 stocks and 3 of 6 years were positive, and the 18 survivorship stocks lost 1.7 bp.
- The move itself was there again before costs: +19.0 bp on the 12 stocks and +22.0 on the 18, clearly better than random entries. So it is an observation about prices, but not one that pays for its costs at the order size of this app.
- These were other stocks on the same days as the search, so even that is weaker than it looks. From December 2021 the same rule lost 4.3 bp on 24 stocks and 11.1 bp on 12 after costs.
- Figures for larger orders or single stocks look better in places. They were reported for information, not tested; choosing them now would be the tuning the protocol forbids.
- The freeze, the checksums and the single run are in `freeze.json` and `result.json`. Changing protocol.md, rule.py or run.py breaks the checksums.

## Opportunity Scanner: what the audit means

- Measurement was correct. The chances fit on average. The ranking failed: ATR / usual move, a ratio of two known numbers, ranks better.
- The conditions are not empty: at the same ATR, stocks with more of them moved more. The effect is small (correlation about 0.10), and the scanner's lead over the plain ATR was gone in 2025 and 2026.
- ATR / usual is a baseline from the audit, not a new scanner. It wins partly because the usual move is itself a noisy 20-day mean. It was not tested for use.
- The 182 stocks were new, but the days are those on which the conditions were chosen. The list is today's F&O list, so stocks that left it are missing.

## Data

15-minute Kite history in `data/research/prices-15m/` (studied stocks) and `prices-15m-fno/` (the other F&O stocks), not in git. The data that was untouched is now used: a new idea needs days after 17 December 2026 for an honest test.
