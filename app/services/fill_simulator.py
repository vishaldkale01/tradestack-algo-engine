"""
app/services/fill_simulator.py
------------------------------
Realistic, deterministic L2/L5 depth-based order book fill simulator (Phase 4).
Drop-in replacement for OrderExecutionService during backtesting and replay simulations.

Features:
1. Live 5-level Order Book tracking per instrument from replayed depth ticks.
2. Latency Injection: Orders placed at event time T arrive at T + latency_ms (default 100ms).
   Adverse selection is captured as ticks between T and T+latency update the book before fill.
3. Market / Aggressive Orders: Sequential depth sweep across 5 levels, Quantity-Weighted Average
   Price (VWAP) calculation, and configurable market impact penalty on depth exhaustion.
4. Limit / Passive Orders: Conservative fills only when opposing displayed depth crosses
   the limit with sufficient quantity; unchanged quotes do not imply queue depletion.
5. Itemized Real Indian Statutory & Broker Transaction Costs (Brokerage, STT, Exchange Txn,
   SEBI Turnover, Stamp Duty, GST).
6. Partial fill representations and full execution audit logging.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timezone, timedelta
from typing import Dict, List, Any, Optional, Union
import uuid
import math
import time
import asyncio

from app.utils.clock import IClock, system_clock, SystemClock, SimulationClock, IST
from app.utils.logger import CustomLogger


@dataclass
class FeeBreakdown:
    brokerage: float = 0.0
    stt: float = 0.0
    exchange_txn_charge: float = 0.0
    sebi_turnover: float = 0.0
    stamp_duty: float = 0.0
    gst: float = 0.0
    total_fees: float = 0.0

    def to_dict(self) -> Dict[str, float]:
        return {
            "brokerage": round(self.brokerage, 4),
            "stt": round(self.stt, 4),
            "exchange_txn_charge": round(self.exchange_txn_charge, 4),
            "sebi_turnover": round(self.sebi_turnover, 6),
            "stamp_duty": round(self.stamp_duty, 4),
            "gst": round(self.gst, 4),
            "total_fees": round(self.total_fees, 4),
        }


class IndianDerivativesFeeEngine:
    """
    Estimates NSE equity-option fees using execution-date schedules.
    Contract-note rounding and account concessions are not modeled.
    - Brokerage: Flat Rs. 20.00 per executed order
    - STT: 0.15% on SELL premium from April 2026 (earlier dated rates below)
    - Exchange plus IPFT: 0.03553% from March 2026
    - SEBI Turnover Fee: Rs. 10 per crore (0.0001% of turnover)
    - Stamp Duty: 0.003% (Rs. 300 per crore) on BUY turnover only
    - GST: 18% on (Brokerage + Exchange Charges + SEBI Fee)
    """

    @staticmethod
    def schedule(trade_date: date) -> dict:
        return {
            "brokerage": 20.0,
            "stt_rate": 0.0015 if trade_date >= date(2026, 4, 1) else (0.001 if trade_date >= date(2024, 10, 1) else 0.000625),
            "exchange_rate": 0.0003553 if trade_date >= date(2026, 3, 1) else (0.0003553 if trade_date >= date(2024, 10, 1) else 0.0005),
            "sebi_rate": 0.000001, "stamp_rate": 0.00003, "gst_rate": 0.18,
        }

    @staticmethod
    def calculate_fees(
        transaction_type: str,
        price: float,
        quantity: int,
        instrument_type: str = "OPT",
        trade_date: Optional[date] = None,
        schedule: Optional[dict] = None,
    ) -> FeeBreakdown:
        if quantity <= 0 or price <= 0:
            return FeeBreakdown()

        txn_type = transaction_type.upper()
        turnover = float(price * quantity)
        # Effective-date schedules: upstox.com/brokerage-charges and NSE/FATAX/73524.
        # Estimates exclude contract-note rounding and account-specific concessions.
        as_of = trade_date or datetime.now(IST).date()
        rates = schedule or IndianDerivativesFeeEngine.schedule(as_of)
        if instrument_type != "OPT":
            raise ValueError("This fee schedule supports NSE equity options only")

        # 1. Brokerage: Flat Rs 20 per executed order
        brokerage = rates['brokerage']

        # 2. Dated STT on option SELL turnover only; 0 on BUY.
        if txn_type == "SELL":
            stt = turnover * rates['stt_rate']
        else:
            stt = 0.0

        # 3. Exchange and IPFT charges on premium turnover.
        exchange_txn = turnover * rates['exchange_rate']

        # 4. SEBI Turnover Charges: Rs. 10 per crore (0.000001)
        sebi = turnover * rates['sebi_rate']

        # 5. Stamp Duty: 0.003% on BUY turnover only; 0 on SELL
        if txn_type == "BUY":
            stamp_duty = turnover * rates['stamp_rate']
        else:
            stamp_duty = 0.0

        # 6. GST: 18% on (Brokerage + Exchange Charges + SEBI Fee)
        gst = rates['gst_rate'] * (brokerage + exchange_txn + sebi)

        total = brokerage + stt + exchange_txn + sebi + stamp_duty + gst

        return FeeBreakdown(
            brokerage=brokerage,
            stt=stt,
            exchange_txn_charge=exchange_txn,
            sebi_turnover=sebi,
            stamp_duty=stamp_duty,
            gst=gst,
            total_fees=total
        )


@dataclass
class BookLevel:
    price: float
    quantity: int
    orders: int = 1


class OrderBookState:
    """Maintains 5 Bid and 5 Ask levels for an instrument."""

    def __init__(self, instrument_key: str):
        self.instrument_key = instrument_key
        self.bids: List[BookLevel] = []  # Sorted descending by price
        self.asks: List[BookLevel] = []  # Sorted ascending by price
        self.ltp: float = 0.0
        self.close: float = 0.0
        self.last_update_ts: float = 0.0

    def update_from_quotes(self, quotes: List[Dict[str, Any]], ltp: Optional[float] = None, ts: float = 0.0):
        """Update L5 book from standard Upstox bidAskQuote array."""
        new_bids = []
        new_asks = []

        for q in quotes:
            bp = float(q.get("bp") or q.get("bidP") or q.get("bid_price") or 0.0)
            bq = int(q.get("bq") or q.get("bidQ") or q.get("bid_quantity") or 0)
            bo = int(q.get("bo") or q.get("bidO") or q.get("bid_orders") or 1)

            ap = float(q.get("ap") or q.get("askP") or q.get("ask_price") or 0.0)
            aq = int(q.get("aq") or q.get("askQ") or q.get("ask_quantity") or 0)
            ao = int(q.get("ao") or q.get("askO") or q.get("ask_orders") or 1)

            if bp > 0 and bq > 0:
                new_bids.append(BookLevel(price=bp, quantity=bq, orders=bo))
            if ap > 0 and aq > 0:
                new_asks.append(BookLevel(price=ap, quantity=aq, orders=ao))

        # Sort: Bids descending, Asks ascending
        self.bids = sorted(new_bids, key=lambda x: x.price, reverse=True)[:5]
        self.asks = sorted(new_asks, key=lambda x: x.price, reverse=False)[:5]

        if ltp is not None and ltp > 0:
            self.ltp = float(ltp)
        elif self.bids and self.asks:
            self.ltp = (self.bids[0].price + self.asks[0].price) / 2.0

        self.last_update_ts = ts

    def total_bid_depth(self) -> int:
        return sum(b.quantity for b in self.bids)

    def total_ask_depth(self) -> int:
        return sum(a.quantity for a in self.asks)

    def best_bid(self) -> Optional[float]:
        return self.bids[0].price if self.bids else None

    def best_ask(self) -> Optional[float]:
        return self.asks[0].price if self.asks else None

    def spread(self) -> float:
        if self.bids and self.asks:
            return max(0.0, self.asks[0].price - self.bids[0].price)
        return 0.0


@dataclass
class FillSlice:
    price: float
    quantity: int
    level_idx: int
    is_penalty: bool = False


@dataclass
class FillResult:
    order_id: str
    instrument_key: str
    transaction_type: str
    requested_qty: int
    filled_qty: int
    remaining_qty: int
    avg_fill_price: float
    signal_ltp: float
    slippage_pts: float
    status: str  # "FILLED", "PARTIALLY_FILLED", "REJECTED", "CANCELLED"
    execution_slices: List[FillSlice] = field(default_factory=list)
    fees: FeeBreakdown = field(default_factory=FeeBreakdown)
    placed_at: str = ""
    filled_at: str = ""
    latency_ms: float = 0.0
    impact_penalty_applied: bool = False


@dataclass
class InFlightOrder:
    order_id: str
    instrument_key: str
    transaction_type: str
    quantity: int
    order_type: str
    price: float
    trigger_price: float
    product: str
    tag: Optional[str]
    placed_at_ts: float  # Virtual epoch seconds
    arrival_ts: float    # Virtual epoch seconds (placed_at_ts + latency_sec)
    placed_at_iso: str
    signal_ltp: float


@dataclass
class PassiveLimitOrder:
    order_id: str
    instrument_key: str
    transaction_type: str
    quantity: int
    price: float
    placed_at_ts: float
    placed_at_iso: str
    queue_ahead: int
    filled_qty: int = 0


class OrderBookFillSimulator:
    """
    High-Fidelity Depth-Aware Fill Simulator (Phase 4).
    Implements the exact method signatures of OrderExecutionService as a drop-in replacement.
    """
    is_fill_simulator = True

    def __init__(
        self,
        access_token: str = "SIM_TOKEN",
        paper_trading: bool = True,
        user_id: str = "SimUser",
        clock: Optional[IClock] = None,
        latency_ms: float = 100.0,
        market_impact_penalty_pct: float = 0.005,  # 0.50% penalty on depth exhaustion
        allow_partial_fills: bool = True
    ):
        self.access_token = access_token
        self.paper_trading = paper_trading
        self.user_id = user_id
        self.clock: IClock = clock or system_clock
        self.latency_ms = float(latency_ms)
        self.latency_sec = self.latency_ms / 1000.0
        self.market_impact_penalty_pct = float(market_impact_penalty_pct)
        self.allow_partial_fills = allow_partial_fills

        self.logger = CustomLogger(f"FillSim_{user_id}")
        self.books: Dict[str, OrderBookState] = {}
        self.orders: Dict[str, Dict[str, Any]] = {}
        self.in_flight_orders: List[InFlightOrder] = []
        self.passive_orders: Dict[str, PassiveLimitOrder] = {}
        self.fill_audit_log: List[FillResult] = []
        self.live_tasks: List[asyncio.Task] = []

    def _is_live_clock(self) -> bool:
        """Check if simulator is running with real wall clock rather than virtual simulation clock."""
        return isinstance(self.clock, SystemClock) or (self.clock == system_clock)

    def get_or_create_book(self, instrument_key: str) -> OrderBookState:
        if instrument_key not in self.books:
            self.books[instrument_key] = OrderBookState(instrument_key)
        return self.books[instrument_key]

    def advance_time(self, current_ts: Union[int, float]) -> List[FillResult]:
        """
        Advance virtual event time in replay/simulation and evaluate any in-flight
        orders whose arrival time (T+latency) has elapsed, using the last-known book state.
        """
        ts_sec = self._to_epoch_sec(current_ts)
        return self._process_in_flight_queue(current_ts=ts_sec)

    def update_book(
        self,
        instrument_key: str,
        depth_quotes: List[Dict[str, Any]],
        ltp: Optional[float] = None,
        recv_ts: Optional[Union[int, float]] = None
    ) -> None:
        """
        Ingest a live depth tick into the simulated order book.
        Evaluates any pending in-flight orders that arrived AT or BEFORE this tick's timestamp (ts_sec)
        BEFORE applying this tick's quotes to the order book. This ensures orders arriving at T+latency
        are evaluated against the last-known book state as of T+latency, independent of when the next tick arrives.
        """
        ts_sec = self._to_epoch_sec(recv_ts) if recv_ts is not None else self.clock.time()

        # 1. Process pending in-flight orders due at or before this tick timestamp (using resting book)
        self._process_in_flight_queue(current_ts=ts_sec)

        # 2. Update book state with the new quotes from this tick
        book = self.get_or_create_book(instrument_key)
        book.update_from_quotes(depth_quotes, ltp=ltp, ts=ts_sec)

        # 3. Process active passive limit orders against updated book
        self._process_passive_orders(instrument_key=instrument_key, current_ts=ts_sec)

    def update_ltp(
        self,
        instrument_key: str,
        ltp: Optional[float] = None,
        recv_ts: Optional[Union[int, float]] = None,
    ) -> None:
        """Refresh last trade price while preserving the last recorded depth snapshot."""
        ts_sec = self._to_epoch_sec(recv_ts) if recv_ts is not None else self.clock.time()
        self._process_in_flight_queue(current_ts=ts_sec)
        book = self.get_or_create_book(instrument_key)
        if ltp is not None and ltp > 0:
            book.ltp = float(ltp)
        book.last_update_ts = ts_sec

    def _to_epoch_sec(self, recv_ts: Union[int, float]) -> float:
        if recv_ts > 1e14:
            return recv_ts / 1e9  # nanoseconds
        elif recv_ts > 1e11:
            return recv_ts / 1e3  # milliseconds
        return float(recv_ts)     # seconds

    def _get_current_event_time(self) -> float:
        return self.clock.time()

    async def place_order(
        self,
        instrument_key: str,
        transaction_type: str,
        quantity: int,
        order_type: str = "MARKET",
        price: float = 0.0,
        trigger_price: float = 0.0,
        product: str = "I",
        tag: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Place an order via the Fill Simulator (matches OrderExecutionService signature).
        """
        order_id = f"SIM_{uuid.uuid4().hex[:8].upper()}"
        now_ts = self._get_current_event_time()
        now_iso = self.clock.now().isoformat()
        
        book = self.get_or_create_book(instrument_key)
        signal_ltp = book.ltp if book.ltp > 0 else price

        in_flight = InFlightOrder(
            order_id=order_id,
            instrument_key=instrument_key,
            transaction_type=transaction_type.upper(),
            quantity=quantity,
            order_type=order_type.upper(),
            price=price,
            trigger_price=trigger_price,
            product=product,
            tag=tag,
            placed_at_ts=now_ts,
            arrival_ts=now_ts + self.latency_sec,
            placed_at_iso=now_iso,
            signal_ltp=signal_ltp
        )

        self.orders[order_id] = {
            "order_id": order_id,
            "instrument_key": instrument_key,
            "transaction_type": transaction_type.upper(),
            "quantity": quantity,
            "order_type": order_type.upper(),
            "price": price,
            "status": "PENDING",
            "placed_at": now_iso,
            "tag": tag
        }

        # If zero latency, execute immediately
        if self.latency_sec <= 0.0:
            fill_res = self._execute_order_arrival(in_flight)
            return {
                "status": "success",
                "data": {"order_id": order_id},
                "simulated": True,
                "fill": fill_res
            }

        # Otherwise enqueue for arrival at placed_at_ts + latency_sec
        self.in_flight_orders.append(in_flight)

        # In live wall-clock mode, schedule an async timer to evaluate fill exactly at T+latency
        # using whatever book is known at that moment, independent of tick arrivals.
        if self._is_live_clock():
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(self._schedule_live_order_arrival(in_flight))
                self.live_tasks.append(task)
            except RuntimeError:
                pass

        return {
            "status": "success",
            "data": {"order_id": order_id},
            "simulated": True
        }

    async def _schedule_live_order_arrival(self, order: InFlightOrder) -> Optional[FillResult]:
        """Live trading timer: fires exactly at T+latency against the last-known order book."""
        await asyncio.sleep(self.latency_sec)
        for i, o in enumerate(self.in_flight_orders):
            if o.order_id == order.order_id:
                self.in_flight_orders.pop(i)
                return self._execute_order_arrival(o)
        return None

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel an open or in-flight order."""
        # Check in-flight
        for i, o in enumerate(self.in_flight_orders):
            if o.order_id == order_id:
                self.in_flight_orders.pop(i)
                if order_id in self.orders:
                    self.orders[order_id]["status"] = "CANCELLED"
                return True

        # Check passive limit orders
        if order_id in self.passive_orders:
            del self.passive_orders[order_id]
            if order_id in self.orders:
                self.orders[order_id]["status"] = "CANCELLED"
            return True

        return True

    async def modify_order(
        self,
        order_id: str,
        order_type: Optional[str] = None,
        price: float = 0.0,
        trigger_price: float = 0.0,
        quantity: Optional[int] = None
    ) -> bool:
        """Modify an active simulated order."""
        if order_id in self.passive_orders:
            p_ord = self.passive_orders[order_id]
            if price > 0:
                p_ord.price = price
            if quantity is not None and quantity > 0:
                p_ord.quantity = quantity
            return True
        return True

    async def get_order_history(self, order_id: Optional[str] = None) -> Dict[str, Any]:
        """Fetch status and fill details for an order."""
        if order_id and order_id in self.orders:
            return {"status": "success", "data": dict(self.orders[order_id])}
        return {"status": "success", "data": list(self.orders.values())}

    def _process_in_flight_queue(self, current_ts: float) -> List[FillResult]:
        """Process in-flight orders whose latency delay has elapsed."""
        if not self.in_flight_orders:
            return []
        ready_orders = []
        remaining_in_flight = []

        for o in self.in_flight_orders:
            if current_ts >= o.arrival_ts:
                ready_orders.append(o)
            else:
                remaining_in_flight.append(o)

        self.in_flight_orders = remaining_in_flight

        fills = []
        for o in ready_orders:
            fill_res = self._execute_order_arrival(o)
            fills.append(fill_res)
        return fills

    def _execute_order_arrival(self, order: InFlightOrder) -> FillResult:
        """Execute order arrival against the current order book state."""
        book = self.get_or_create_book(order.instrument_key)

        if order.order_type in ["MARKET", "LIMIT_AGGRESSIVE"]:
            return self._fill_market_order(order, book)
        elif order.order_type == "LIMIT":
            # Check if limit is immediately marketable (crosses the spread)
            if order.transaction_type == "BUY" and book.asks and order.price >= book.asks[0].price:
                return self._fill_market_order(order, book, max_limit_price=order.price)
            elif order.transaction_type == "SELL" and book.bids and order.price <= book.bids[0].price:
                return self._fill_market_order(order, book, min_limit_price=order.price)
            else:
                # Place as passive limit order in queue
                return self._register_passive_limit_order(order, book)
        else:
            # Fallback to market sweep
            return self._fill_market_order(order, book)

    def _fill_market_order(
        self,
        order: InFlightOrder,
        book: OrderBookState,
        max_limit_price: Optional[float] = None,
        min_limit_price: Optional[float] = None
    ) -> FillResult:
        """
        Execute an aggressive market order by sweeping across available 5 depth levels.
        If requested quantity exceeds total depth, apply the market impact penalty.
        """
        req_qty = order.quantity
        rem_qty = req_qty
        slices: List[FillSlice] = []

        levels = book.asks if order.transaction_type == "BUY" else book.bids
        impact_penalty_applied = False

        # Missing executable depth is not an observed fill. Keep the requested
        # quantity unfilled instead of inventing a premium (previously even 100).
        if levels:
            # Capture initial total depth before sweeping
            initial_total_depth = sum(l.quantity for l in levels)

            # Sweep available depth levels
            for idx, level in enumerate(levels):
                if rem_qty <= 0:
                    break

                # For limit orders sweeping marketable levels, respect limit price boundary
                if max_limit_price is not None and level.price > max_limit_price:
                    break
                if min_limit_price is not None and level.price < min_limit_price:
                    break

                fill_from_level = min(rem_qty, level.quantity)
                if fill_from_level > 0:
                    slices.append(FillSlice(price=level.price, quantity=fill_from_level, level_idx=idx))
                    rem_qty -= fill_from_level
                    # Decrement level quantity
                    level.quantity -= fill_from_level

            # If unfilled quantity remains after exhausting all 5 levels
            if rem_qty > 0 and max_limit_price is None and min_limit_price is None:
                last_level_price = levels[-1].price
                total_depth = max(1, initial_total_depth)
                
                # Market Impact Penalty Formula:
                # P_pen = P_last * (1 + impact_pct * (Q_unfilled / Q_depth))
                overrun_ratio = rem_qty / total_depth
                impact_factor = self.market_impact_penalty_pct * overrun_ratio

                if order.transaction_type == "BUY":
                    pen_price = last_level_price * (1.0 + impact_factor)
                else:
                    pen_price = max(0.05, last_level_price * (1.0 - impact_factor))

                slices.append(FillSlice(price=pen_price, quantity=rem_qty, level_idx=len(levels), is_penalty=True))
                impact_penalty_applied = True
                rem_qty = 0

        # Calculate Quantity-Weighted Average Fill Price (VWAP)
        total_filled = sum(s.quantity for s in slices)
        total_cost = sum(s.price * s.quantity for s in slices)
        avg_fill_price = (total_cost / total_filled) if total_filled > 0 else 0.0

        # Slippage vs LTP at the moment the signal was generated
        sig_ltp = order.signal_ltp if order.signal_ltp > 0 else avg_fill_price
        slippage_pts = (avg_fill_price - sig_ltp) if order.transaction_type == "BUY" else (sig_ltp - avg_fill_price)

        # Calculate real statutory fees & taxes
        fees = IndianDerivativesFeeEngine.calculate_fees(
            transaction_type=order.transaction_type,
            price=avg_fill_price,
            quantity=total_filled,
            instrument_type="OPT",
            trade_date=self.clock.now().date(),
            schedule=getattr(self, 'fee_schedule', None),
        )

        # Determine filled timestamp: exact arrival timestamp T + latency
        try:
            arrival_dt = datetime.fromtimestamp(order.arrival_ts, tz=timezone.utc).astimezone(IST).replace(tzinfo=None)
            filled_iso = arrival_dt.isoformat()
        except Exception:
            filled_iso = self.clock.now().isoformat()

        fill_res = FillResult(
            order_id=order.order_id,
            instrument_key=order.instrument_key,
            transaction_type=order.transaction_type,
            requested_qty=req_qty,
            filled_qty=total_filled,
            remaining_qty=rem_qty,
            avg_fill_price=avg_fill_price,
            signal_ltp=sig_ltp,
            slippage_pts=slippage_pts,
            status="FILLED" if rem_qty == 0 else ("PARTIALLY_FILLED" if total_filled > 0 else "REJECTED"),
            execution_slices=slices,
            fees=fees,
            placed_at=order.placed_at_iso,
            filled_at=filled_iso,
            latency_ms=self.latency_ms,
            impact_penalty_applied=impact_penalty_applied
        )

        self.fill_audit_log.append(fill_res)

        # Update order master record
        if order.order_id in self.orders:
            self.orders[order.order_id].update({
                "status": fill_res.status,
                "filled_qty": total_filled,
                "avg_price": avg_fill_price,
                "filled_at": filled_iso,
                "fees": fees.to_dict(),
                "slippage_pts": slippage_pts,
                "latency_ms": self.latency_ms,
            })

        return fill_res

    def _register_passive_limit_order(self, order: InFlightOrder, book: OrderBookState) -> FillResult:
        """Register passive limit order and determine its queue-ahead position."""
        # Calculate queue ahead (quantity existing at that price level)
        queue_ahead = 0
        levels = book.bids if order.transaction_type == "BUY" else book.asks
        for l in levels:
            if abs(l.price - order.price) < 0.01:
                queue_ahead = l.quantity
                break

        passive = PassiveLimitOrder(
            order_id=order.order_id,
            instrument_key=order.instrument_key,
            transaction_type=order.transaction_type,
            quantity=order.quantity,
            price=order.price,
            placed_at_ts=order.placed_at_ts,
            placed_at_iso=order.placed_at_iso,
            queue_ahead=queue_ahead,
            filled_qty=0
        )
        self.passive_orders[order.order_id] = passive

        if order.order_id in self.orders:
            self.orders[order.order_id]["status"] = "OPEN"
            self.orders[order.order_id]["queue_ahead"] = queue_ahead

        return FillResult(
            order_id=order.order_id,
            instrument_key=order.instrument_key,
            transaction_type=order.transaction_type,
            requested_qty=order.quantity,
            filled_qty=0,
            remaining_qty=order.quantity,
            avg_fill_price=0.0,
            signal_ltp=order.signal_ltp,
            slippage_pts=0.0,
            status="OPEN",
            placed_at=order.placed_at_iso,
            filled_at=""
        )

    def _process_passive_orders(self, instrument_key: str, current_ts: float) -> None:
        """Evaluate passive limit orders against updated market book / LTP."""
        if not self.passive_orders:
            return
        book = self.get_or_create_book(instrument_key)
        filled_order_ids = []

        for ord_id, p_ord in list(self.passive_orders.items()):
            if p_ord.instrument_key != instrument_key:
                continue

            fill_triggered = False

            # Quote repetition and an unchanged last-trade price do not prove
            # queue consumption. Conservatively require enough crossing quotes.
            levels = book.asks if p_ord.transaction_type == "BUY" else book.bids
            eligible = [level for level in levels if (
                level.price <= p_ord.price if p_ord.transaction_type == "BUY"
                else level.price >= p_ord.price
            )]
            fill_triggered = sum(level.quantity for level in eligible) >= p_ord.quantity

            if fill_triggered:
                remaining = p_ord.quantity
                for level in eligible:
                    consumed = min(remaining, level.quantity)
                    level.quantity -= consumed
                    remaining -= consumed
                    if remaining == 0:
                        break
                fees = IndianDerivativesFeeEngine.calculate_fees(
                    transaction_type=p_ord.transaction_type,
                    price=p_ord.price,
                    quantity=p_ord.quantity,
                    instrument_type="OPT",
                    trade_date=self.clock.now().date(),
                    schedule=getattr(self, 'fee_schedule', None),
                )
                fill_res = FillResult(
                    order_id=p_ord.order_id,
                    instrument_key=p_ord.instrument_key,
                    transaction_type=p_ord.transaction_type,
                    requested_qty=p_ord.quantity,
                    filled_qty=p_ord.quantity,
                    remaining_qty=0,
                    avg_fill_price=p_ord.price,
                    signal_ltp=p_ord.price,
                    slippage_pts=0.0,
                    status="FILLED",
                    execution_slices=[FillSlice(price=p_ord.price, quantity=p_ord.quantity, level_idx=0)],
                    fees=fees,
                    placed_at=p_ord.placed_at_iso,
                    filled_at=datetime.fromtimestamp(current_ts, tz=timezone.utc).astimezone(IST).replace(tzinfo=None).isoformat(),
                    latency_ms=self.latency_ms
                )
                self.fill_audit_log.append(fill_res)

                if ord_id in self.orders:
                    self.orders[ord_id].update({
                        "status": "FILLED",
                        "filled_qty": p_ord.quantity,
                        "avg_price": p_ord.price,
                        "filled_at": self.clock.now().isoformat(),
                        "fees": fees.to_dict()
                    })

                filled_order_ids.append(ord_id)

        for fid in filled_order_ids:
            self.passive_orders.pop(fid, None)

    def get_fill_audit_dataframe(self):
        """Convert all fills into a pandas DataFrame for reporting."""
        import pandas as pd
        records = []
        for f in self.fill_audit_log:
            d = {
                "order_id": f.order_id,
                "instrument_key": f.instrument_key,
                "type": f.transaction_type,
                "requested_qty": f.requested_qty,
                "filled_qty": f.filled_qty,
                "avg_price": round(f.avg_fill_price, 2),
                "signal_ltp": round(f.signal_ltp, 2),
                "slippage_pts": round(f.slippage_pts, 2),
                "brokerage": f.fees.brokerage,
                "stt": f.fees.stt,
                "exchange_txn": f.fees.exchange_txn_charge,
                "sebi": f.fees.sebi_turnover,
                "stamp_duty": f.fees.stamp_duty,
                "gst": f.fees.gst,
                "total_fees": f.fees.total_fees,
                "impact_penalty": f.impact_penalty_applied,
                "placed_at": f.placed_at,
                "filled_at": f.filled_at
            }
            records.append(d)
        return pd.DataFrame(records)
