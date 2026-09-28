"""
app/services/position_manager.py
----------------------------------
Handles all order execution, PnL computation, depth/spread gating,
sizing audits, and trade-record persistence.

Extracted from UserTrader to reduce the complexity of trading_manager.py
and make each concern independently testable.
"""

import math
from datetime import datetime
from typing import Dict, Optional, Tuple

from app.database import get_database
from app.models.trade import VirtualTrade, TradeStatus, TradeType, TradeEntry, RiskParams, TradeExit, TradePnL
from app.services.order_execution_service import OrderExecutionService
from app.services.market_data_service import MarketDataService
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.utils.logger import CustomLogger
from app.utils.clock import IClock, system_clock


class PositionManager:
    """
    Responsible for:
      - Depth & spread gating before entry
      - Lot sizing and sizing audits
      - Placing entry / exit / partial exit orders
      - Fetching exit option LTP (live → cached → fallback)
      - Computing and recording PnL
      - Persisting trade records to MongoDB
    """

    def __init__(
        self,
        user_id: str,
        config: dict,
        lot_size: int,
        execution_service: OrderExecutionService,
        market_data_service: MarketDataService,
        logger: CustomLogger,
        clock: Optional[IClock] = None,
    ):
        self.user_id = user_id
        self.config = config
        self.lot_size = lot_size
        self.execution_service = execution_service
        self.market_data_service = market_data_service
        self.logger = logger
        self.clock = clock or system_clock

    # ------------------------------------------------------------------
    # Depth & Spread Gating
    # ------------------------------------------------------------------

    def check_depth_gating(self, strike_label: str, strike_metadata: Dict, signal: dict) -> Tuple[bool, str]:
        """
        Validates spread width and ask-side depth before allowing entry.

        Returns:
            (ok, rejection_reason) — ok=True means the signal may proceed.
        """
        if not self.config.get("ENABLE_DEPTH_GATING", False):
            return True, ""

        meta = strike_metadata.get(strike_label)
        if not meta:
            return True, ""  # No metadata, allow through (metadata may be building up)

        depth = meta.get('depth', [])
        if not depth:
            reason = f"No Market Depth data available for {strike_label}"
            self.logger.mandatory(f"[BLOCKED] Signal REJECTED (Depth): {reason}")
            return False, "blocked_by_no_depth"

        # 1. Spread Check
        best_bid = depth[0]['bp']
        best_ask = depth[0]['ap']
        spread = best_ask - best_bid
        max_spread = self.config.get("MAX_SPREAD_WIDTH", 5.0)
        if best_bid > 0 and best_ask > 0 and spread > max_spread:
            self.logger.info(
                f"[ANALYSIS] NEUTRAL | blocked_by_wide_spread | setup={signal.get('setup')} | "
                f"direction={signal.get('signal')} | price={signal.get('entry_price', 0.0):.2f} | "
                f"atr={signal.get('atr', 0.0):.2f}"
            )
            self.logger.mandatory(
                f"[BLOCKED] Signal REJECTED (Spread): blocked_by_wide_spread for "
                f"{strike_label} (Spread: Rs.{spread:.2f} > Max: Rs.{max_spread:.2f})"
            )
            return False, "blocked_by_wide_spread"

        # 2. Liquidity (Depth Qty) Check
        min_depth_qty = self.config.get("MIN_DEPTH_QTY", 30)
        cumulative_qty = sum(level['aq'] for level in depth[:5])

        self.logger.mandatory(
            f"📊 [DEPTH_AUDIT] {strike_label} | Best Bid: Rs.{best_bid:.2f} | "
            f"Best Ask: Rs.{best_ask:.2f} | Spread: Rs.{spread:.2f} | "
            f"5-Level Ask Qty: {cumulative_qty} | Min Req: {min_depth_qty} | "
            f"Raw Depth: {depth[:3]}"
        )

        if cumulative_qty < min_depth_qty:
            self.logger.info(
                f"[ANALYSIS] NEUTRAL | blocked_by_thin_depth | setup={signal.get('setup')} | "
                f"direction={signal.get('signal')} | price={signal.get('entry_price', 0.0):.2f} | "
                f"atr={signal.get('atr', 0.0):.2f}"
            )
            self.logger.mandatory(
                f"[BLOCKED] Signal REJECTED (Depth): blocked_by_thin_depth for "
                f"{strike_label} (Depth: {cumulative_qty} < Min: {min_depth_qty})"
            )
            return False, "blocked_by_thin_depth"

        # 3. Order Flow Imbalance (OFI) & Queue Stacking Check (Bouchaud & Cont Microstructure)
        if self.config.get("ENABLE_OFI_DEPTH_GATING", True):
            total_bid_qty = sum(level.get('bq', 0) for level in depth[:5])
            total_ask_qty = sum(level.get('aq', 0) for level in depth[:5])
            max_imbalance = self.config.get("MAX_DEPTH_IMBALANCE_RATIO", 3.0)
            
            sig_type = signal.get("signal", "")
            if sig_type == "BUY_CALL" and total_bid_qty > 0:
                if total_ask_qty > (max_imbalance * total_bid_qty):
                    reason = f"blocked_by_heavy_ask_stacking (Ask:{total_ask_qty} > {max_imbalance}x Bid:{total_bid_qty})"
                    self.logger.info(
                        f"[ANALYSIS] NEUTRAL | {reason} | setup={signal.get('setup')} | "
                        f"direction={sig_type} | price={signal.get('entry_price', 0.0):.2f}"
                    )
                    self.logger.mandatory(f"[BLOCKED] Signal REJECTED (OFI): {reason} on {strike_label}")
                    return False, "blocked_by_heavy_ask_stacking"
            elif sig_type == "BUY_PUT" and total_ask_qty > 0:
                if total_bid_qty > (max_imbalance * total_ask_qty):
                    reason = f"blocked_by_heavy_bid_stacking (Bid:{total_bid_qty} > {max_imbalance}x Ask:{total_ask_qty})"
                    self.logger.info(
                        f"[ANALYSIS] NEUTRAL | {reason} | setup={signal.get('setup')} | "
                        f"direction={sig_type} | price={signal.get('entry_price', 0.0):.2f}"
                    )
                    self.logger.mandatory(f"[BLOCKED] Signal REJECTED (OFI): {reason} on {strike_label}")
                    return False, "blocked_by_heavy_bid_stacking"

        return True, ""

    # ------------------------------------------------------------------
    # Lot Sizing
    # ------------------------------------------------------------------

    def calculate_order_qty(self, signal: dict) -> Tuple[int, float]:
        """
        Calculate the number of contracts to order.

        Returns:
            (qty, effective_size_multiplier)
        """
        base_lots = self.config.get("lots", 1)
        size_multiplier = signal.get("size_multiplier", 1.0)
        lots = base_lots * size_multiplier

        raw_qty = lots * self.lot_size
        full_lots = max(1, math.ceil(raw_qty / self.lot_size))
        qty = int(full_lots * self.lot_size)

        rounding_applied = qty != int(raw_qty)
        effective_size_multiplier = float(qty / (base_lots * self.lot_size))

        self.logger.mandatory(
            f"[SIZING_AUDIT] requested_size_multiplier={size_multiplier:.2f} | "
            f"requested_qty={int(raw_qty)} | actual_qty={qty} | "
            f"effective_size_multiplier={effective_size_multiplier:.2f} | "
            f"rounding_applied={rounding_applied}"
        )

        if qty != int(raw_qty):
            self.logger.warning(
                f"[ORDER] 'lots' config value ({lots}) produced {int(raw_qty)} qty "
                f"(not a full lot of {self.lot_size}). Rounded to {full_lots} lot(s) → qty={qty}."
            )

        self.logger.mandatory(
            f"[ORDER] Quantity={qty} ({full_lots} lot × {self.lot_size} qty/lot)"
        )
        return qty, effective_size_multiplier

    # ------------------------------------------------------------------
    # Entry
    # ------------------------------------------------------------------

    async def place_entry(
        self,
        instrument_key: str,
        qty: int,
        option_ltp: float,
        signal: dict,
        strike_label: str,
        strike_key: str,
    ) -> Tuple[Optional[ActiveTradeContext], Optional[str]]:
        """
        Place an entry order and build an ActiveTradeContext.

        Returns:
            (active_trade_context, order_id)  — or (None, None) on failure.
        """
        limit_price = 0.0
        if option_ltp > 0:
            limit_price = round(option_ltp * 1.02, 1)  # 2% max slippage
            order_type = "LIMIT"
        else:
            order_type = "MARKET"

        order_resp = await self.execution_service.place_order(
            instrument_key=instrument_key,
            transaction_type="BUY",
            quantity=qty,
            order_type=order_type,
            price=limit_price,
            tag="ENTRY",
        )
        print(f"order response {order_resp}")

        if order_resp.get("status") == "error":
            print(f"[ERROR] Order Execution Failed: {order_resp.get('message')}")
            return None, None

        order_id = order_resp.get("data", {}).get("order_id")
        self.logger.mandatory(
            f"EXECUTION_LTP: {instrument_key} @ {option_ltp if option_ltp > 0 else 'MARKET'}"
        )

        trade_type = TradeType.CALL if "CALL" in signal['signal'] else TradeType.PUT
        v_trade = VirtualTrade(
            user_id=self.user_id,
            symbol=instrument_key,
            label=strike_label,
            trade_type=trade_type,
            quantity=qty,
            mode="PAPER" if self.config.get("PAPER_TRADING", True) else "LIVE",
            status=TradeStatus.SUBMITTED,
            entry=TradeEntry(
                price=option_ltp if option_ltp > 0 else limit_price,
                order_id=order_id,
                time=signal.get('timestamp'),
                signal_id=signal.get('signal_id'),
                index_price=signal['entry_price'],
            ),
            risk_params=RiskParams(
                initial_sl=signal['stop_loss'],
                trailing_sl=signal['stop_loss'],
                target=signal['target'],
            ),
        )

        active_trade = ActiveTradeContext(
            v_trade,
            atr=signal['atr'],
            sl=signal['stop_loss'],
            target=signal['target'],
            entry_order_id=order_id,
        )

        # Persist initial trade record
        db = await get_database()
        await db.trades.insert_one(v_trade.model_dump())

        print(f"[OK] Trade Initialized (Order {order_id})")
        return active_trade, order_id

    # ------------------------------------------------------------------
    # Exit
    # ------------------------------------------------------------------

    async def fetch_exit_ltp(
        self, active_trade: ActiveTradeContext, strike_metadata: Dict
    ) -> Tuple[float, str, float]:
        """
        Retrieve exit option price using a waterfall of sources:
          Priority 1: Live REST API
          Priority 2: Cached WebSocket LTP
          Priority 3: Entry price (zero PnL as last resort)

        Returns:
            (exit_option_price, ltp_source, ltp_age_seconds)
        """
        exit_option_price = 0.0
        ltp_source = "LIVE_LTP"
        ltp_age_seconds = 0.0

        try:
            exit_option_price = await self.market_data_service.get_market_status(
                active_trade.trade.symbol
            )
            if exit_option_price > 0:
                self.logger.info(
                    f"[EXIT] Live LTP fetched for {active_trade.trade.symbol}: {exit_option_price}"
                )
        except Exception as ltp_ex:
            self.logger.warning(f"[EXIT] Live LTP fetch failed: {ltp_ex}. Falling back to cache.")

        if exit_option_price == 0:
            for label, meta in strike_metadata.items():
                if meta.get('instrument_key') == active_trade.trade.symbol:
                    exit_option_price = meta.get('ltp', 0)
                    last_update = meta.get('last_update_time')
                    if exit_option_price > 0:
                        ltp_source = "CACHED_LTP"
                        ltp_age_seconds = (
                            (self.clock.now() - last_update).total_seconds() if last_update else 999.0
                        )
                        self.logger.warning(
                            f"[EXIT] Using cached LTP for {active_trade.trade.symbol}: "
                            f"{exit_option_price} (Age: {ltp_age_seconds:.2f}s)"
                        )
                        if ltp_age_seconds > 2.0:
                            self.logger.warning(
                                f"[EXIT] ⚠️ STALE PRICE WARNING: Cached LTP age ({ltp_age_seconds:.2f}s) "
                                f"is greater than 2 seconds!"
                            )
                    break

        if exit_option_price == 0 or exit_option_price > 10000:
            self.logger.warning(
                f"[EXIT] Could not get valid option LTP for {active_trade.trade.symbol}. "
                f"Using entry price — PnL will be 0."
            )
            exit_option_price = active_trade.entry_price
            ltp_source = "ENTRY_FALLBACK"
            ltp_age_seconds = 999.0

        return exit_option_price, ltp_source, ltp_age_seconds

    async def execute_full_exit(
        self,
        active_trade: ActiveTradeContext,
        strike_metadata: Dict,
        reason: str,
        ltp: float,
    ) -> float:
        """
        Execute a market exit order, compute PnL, update the trade record in DB.

        Returns:
            PnL amount (float).
        """
        exit_resp = await self.execution_service.place_order(
            instrument_key=active_trade.trade.symbol,
            transaction_type="SELL",
            quantity=active_trade.trade.quantity,
            order_type="MARKET",
            tag="EXIT",
        )

        exit_option_price, ltp_source, ltp_age_seconds = await self.fetch_exit_ltp(
            active_trade, strike_metadata
        )

        entry = active_trade.entry_price
        pnl_amt = float((exit_option_price - entry) * active_trade.trade.quantity)

        # Sanity check: SL exit must not show profit
        trade_type = active_trade.trade.trade_type
        trade_type_name = trade_type.name if hasattr(trade_type, "name") else str(trade_type)
        if reason == "STOP_LOSS" and pnl_amt > 0:
            self.logger.warning(
                f"[EXIT] ⚠️ Sanity check FAILED: STOP_LOSS exit on {trade_type_name} shows PROFIT "
                f"(entry={entry}, exit={exit_option_price}, pnl={pnl_amt:.2f}). "
                f"Exit price is likely stale. Forcing PnL to use entry price (0 loss recorded)."
            )
            exit_option_price = entry
            pnl_amt = 0.0

        # Persist trade record
        active_trade.trade.status = TradeStatus.CLOSED
        active_trade.trade.exit.time = self.clock.now()
        active_trade.trade.exit.price = float(exit_option_price)
        active_trade.trade.exit.order_id = exit_resp.get("data", {}).get("order_id")
        active_trade.trade.exit.reason = reason
        active_trade.trade.exit.ltp_source = ltp_source
        active_trade.trade.exit.ltp_age_seconds = float(ltp_age_seconds)
        active_trade.trade.pnl.absolute = float(pnl_amt)

        db = await get_database()
        await db.trades.update_one(
            {"id": active_trade.trade.id},
            {"$set": active_trade.trade.model_dump()},
            upsert=True,
        )

        self.logger.mandatory(
            f"EXIT Trade CLOSED ({reason}) PnL: {pnl_amt} | "
            f"OrderID: {exit_resp.get('data', {}).get('order_id')}"
        )
        return pnl_amt

    async def execute_partial_exit(self, active_trade: ActiveTradeContext, fraction: float) -> None:
        """
        Sell a fraction of the current position. Logs a sizing audit.

        Args:
            active_trade: The current active trade.
            fraction:     Proportion to exit (e.g. 0.5 = 50%).
        """
        raw_partial_qty = active_trade.trade.quantity * fraction
        partial_lots = round(raw_partial_qty / self.lot_size)
        partial_qty = int(partial_lots * self.lot_size)

        if partial_qty > 0:
            self.logger.mandatory(f"Triggering PARTIAL EXIT for {partial_qty} lots.")
            await self.execution_service.place_order(
                instrument_key=active_trade.trade.symbol,
                transaction_type="SELL",
                quantity=partial_qty,
                order_type="MARKET",
                tag="PARTIAL_EXIT",
            )
            active_trade.trade.quantity -= partial_qty
            self.logger.info(
                f"Partial Exit placed. Remaining quantity: {active_trade.trade.quantity}"
            )
        else:
            skipped_reason = (
                f"calculated partial quantity {raw_partial_qty:.1f} is less than "
                f"minimum lot size of {self.lot_size}"
            )
            self.logger.warning(
                f"[PARTIAL_EXIT_AUDIT] partial_exit_skipped_reason='{skipped_reason}'"
            )
            self.logger.warning(
                f"Partial exit calculated quantity ({raw_partial_qty:.1f}) is less than "
                f"a single lot of {self.lot_size} (or rounds to 0). Skipping partial exit."
            )
