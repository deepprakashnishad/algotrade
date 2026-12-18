"""Scanners that filter stocks, run one after the other as a pipeline. See docs/scanners.md.

- ``kinds``: what a scanner can measure. A new kind is one decorated function.
- ``liquidity``: a kind with several filters, which returns a record with its reasons.
- ``consolidation``: ranges of 8 to 30 days and fresh breakouts, breakdowns and sweeps of them.
- ``store``: saved scanners and pipelines, in a local file until there is a database.
- ``pipeline``: runs them over a list of stocks.

They only read prices. A stock that passes is a name on a list: no signal, and no order.
"""

from . import consolidation, liquidity  # noqa: F401  (register their kinds)
