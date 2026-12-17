"""Core data types shared by every engine. Broker-agnostic on purpose."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import date, datetime

from .codec import saved

# Zerodha products. MIS is intraday margin and must be flat the same day; CNC is
# delivery and may be held overnight.
MIS, CNC = "MIS", "CNC"


@saved
class Direction(str, enum.Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"

    @property
    def sign(self) -> int:
        return 1 if self is Direction.BULLISH else -1


@saved
class Side(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> "Side":
        return Side.SELL if self is Side.BUY else Side.BUY


@saved
class InstrumentType(str, enum.Enum):
    EQ = "EQ"
    INDEX = "INDEX"  # tradable only via its derivatives
    CE = "CE"
    PE = "PE"
    FUT = "FUT"


@saved
@dataclass(frozen=True)
class Instrument:
    token: int
    tradingsymbol: str
    exchange: str  # NSE, BSE, NFO, BFO
    instrument_type: InstrumentType
    lot_size: int = 1
    tick_size: float = 0.05
    name: str = ""  # underlying name for derivatives, e.g. NIFTY, RELIANCE
    strike: float = 0.0
    expiry: date | None = None
    freeze_qty: int | None = None  # exchange max quantity per order

    @property
    def key(self) -> str:
        return f"{self.exchange}:{self.tradingsymbol}"

    @property
    def is_option(self) -> bool:
        return self.instrument_type in (InstrumentType.CE, InstrumentType.PE)

    @property
    def is_index(self) -> bool:
        return self.instrument_type is InstrumentType.INDEX

    @property
    def is_stock_option(self) -> bool:
        return self.is_option and self.name not in INDEX_OPTION_NAMES


INDEX_OPTION_NAMES = frozenset(
    {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX", "SENSEX50"}
)


@dataclass(slots=True)
class Tick:
    token: int
    ltp: float
    exchange_ts: datetime  # IST-aware; when the exchange says the trade happened
    recv_mono_ns: int  # when we received it (monotonic), for staleness/latency
    volume: int | None = None  # cumulative day volume (None for indices)
    bid: float | None = None
    ask: float | None = None
    bid_qty: int | None = None  # quantity at best bid
    ask_qty: int | None = None  # quantity at best ask


@dataclass(slots=True)
class Candle:
    token: int
    timeframe: int  # minutes
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    complete: bool = False
    ticks: int = 0

    @property
    def end(self) -> datetime:
        from datetime import timedelta

        return self.start + timedelta(minutes=self.timeframe)

    def copy(self) -> "Candle":
        return Candle(
            self.token, self.timeframe, self.start, self.open, self.high, self.low,
            self.close, self.volume, self.complete, self.ticks,
        )


class OrderStatus(str, enum.Enum):
    PENDING = "PENDING"  # created locally, not yet acknowledged
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    COMPLETE = "COMPLETE"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

    @property
    def terminal(self) -> bool:
        return self in (OrderStatus.COMPLETE, OrderStatus.CANCELLED, OrderStatus.REJECTED)


class OrderType(str, enum.Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL = "SL"  # stop-loss limit: becomes a LIMIT at ``price`` once ``trigger_price`` trades


@dataclass
class OrderRequest:
    instrument: Instrument
    side: Side
    quantity: int
    order_type: OrderType
    price: float | None = None
    product: str = "MIS"
    tag: str = ""
    market_protection: float | None = None  # % ; required by Kite for MARKET orders
    trigger_price: float | None = None  # SL orders only


@dataclass
class OrderUpdate:
    """Normalised broker order state. ``filled_qty``/``avg_price`` are cumulative."""

    order_id: str
    status: OrderStatus
    filled_qty: int
    avg_price: float
    quantity: int
    status_message: str = ""
    recv_mono_ns: int = 0
    exchange_ts: datetime | None = None


@dataclass
class BrokerPosition:
    instrument: Instrument
    net_qty: int  # +long / -short
    avg_price: float
    product: str = "MIS"
    realised_pnl: float = 0.0
    ltp: float = 0.0


@dataclass
class Fill:
    order_id: str
    qty: int
    price: float
    mono_ns: int


@dataclass
class TradeRecord:
    trade_id: str
    strategy: str
    instrument: str
    side: Side
    qty: int
    entry_price: float
    exit_price: float
    entry_time: datetime
    exit_time: datetime
    gross_pnl: float
    charges: float
    net_pnl: float
    exit_reason: str
    slippage: float = 0.0
    meta: dict = field(default_factory=dict)  # latencies, exit slippage, stop history...


@dataclass
class BrokerOrder:
    """An order as the broker reports it (used at startup to find live protective stops)."""

    order_id: str
    exchange: str
    tradingsymbol: str
    side: Side
    quantity: int
    filled_qty: int
    order_type: OrderType
    price: float | None
    trigger_price: float | None
    status: OrderStatus
    tag: str = ""
