"""Broker interface. The execution engine depends only on this protocol, so
paper trading, the live Kite adapter and test fakes are interchangeable."""

from __future__ import annotations

from typing import Protocol

from ..models import BrokerOrder, BrokerPosition, Instrument, OrderRequest, OrderType, OrderUpdate


class BrokerError(RuntimeError):
    """The broker refused or failed a request (network error, API rejection...)."""


class Broker(Protocol):
    def place_order(self, req: OrderRequest) -> str:
        """Returns the order id, or raises BrokerError."""

    def modify_order(self, order_id: str, price: float | None = None, trigger_price: float | None = None,
                     quantity: int | None = None, order_type: OrderType | None = None) -> None:
        """Modify a pending order. Changing an SL order to LIMIT/MARKET turns a
        protective stop into an immediate exit without a second order."""

    def cancel_order(self, order_id: str) -> None: ...

    def drain_updates(self) -> list[OrderUpdate]:
        """Order updates received since the last call (push channel)."""

    def order_status(self, order_ids: list[str]) -> list[OrderUpdate]:
        """Current state of the given orders (pull channel, fallback for missed pushes)."""

    def positions(self) -> list[BrokerPosition]:
        """Net positions for the day, all products. The source of truth for square-off."""

    def ltp(self, instruments: list[Instrument]) -> dict[int, float]: ...

    def open_orders(self) -> list[BrokerOrder]:
        """All non-terminal orders for the day."""
