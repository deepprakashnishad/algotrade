"""Zerodha transaction charges (equity intraday and delivery, and options).

Rates are configurable in ``ChargesConfig``; defaults match zerodha.com/charges
as of Dec 2026. Results are estimates (exchanges round per contract note).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import ChargesConfig
from ..models import Instrument, Side

CRORE = 1e7


@dataclass
class ChargeBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    txn: float = 0.0
    sebi: float = 0.0
    stamp: float = 0.0
    gst: float = 0.0
    dp: float = 0.0

    @property
    def total(self) -> float:
        return self.brokerage + self.stt + self.txn + self.sebi + self.stamp + self.gst + self.dp

    def __add__(self, o: "ChargeBreakdown") -> "ChargeBreakdown":
        return ChargeBreakdown(*(a + b for a, b in zip(self._t(), o._t())))

    def _t(self):
        return (self.brokerage, self.stt, self.txn, self.sebi, self.stamp, self.gst, self.dp)


def order_charges(inst: Instrument, side: Side, qty: int, price: float, cfg: ChargesConfig,
                  delivery: bool = False) -> ChargeBreakdown:
    """Charges for one executed order (one leg). ``delivery``: equity held overnight."""
    turnover = qty * price
    bse = inst.exchange in ("BSE", "BFO")
    c = ChargeBreakdown()
    if inst.is_option:
        c.brokerage = cfg.opt_brokerage_flat if qty > 0 else 0.0
        c.stt = turnover * cfg.opt_stt_sell_pct / 100 if side is Side.SELL else 0.0
        c.txn = turnover * (cfg.opt_txn_pct_bse if bse else cfg.opt_txn_pct_nse) / 100
    elif delivery:
        c.stt = turnover * cfg.delivery_stt_pct / 100
        c.txn = turnover * (cfg.eq_txn_pct_bse if bse else cfg.eq_txn_pct_nse) / 100
        c.dp = cfg.delivery_dp_sell_flat if side is Side.SELL else 0.0
    else:
        c.brokerage = min(turnover * cfg.eq_brokerage_pct / 100, cfg.eq_brokerage_cap)
        c.stt = turnover * cfg.eq_stt_sell_pct / 100 if side is Side.SELL else 0.0
        c.txn = turnover * (cfg.eq_txn_pct_bse if bse else cfg.eq_txn_pct_nse) / 100
    c.sebi = turnover * cfg.sebi_per_crore / CRORE
    stamp_pct = cfg.delivery_stamp_buy_pct if delivery and not inst.is_option else cfg.stamp_buy_pct
    c.stamp = turnover * stamp_pct / 100 if side is Side.BUY else 0.0
    c.gst = (c.brokerage + c.sebi + c.txn) * cfg.gst_pct / 100
    return c


def round_trip_charges(inst: Instrument, entry_side: Side, qty: int, entry_price: float, exit_price: float,
                       cfg: ChargesConfig, delivery: bool = False) -> ChargeBreakdown:
    return order_charges(inst, entry_side, qty, entry_price, cfg, delivery) + order_charges(
        inst, entry_side.opposite, qty, exit_price, cfg, delivery)
