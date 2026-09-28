import asyncio
import pandas as pd
from app.services.websocket_client import UpstoxWebSocket
from app.services.trend_analyzer import TrendAnalyzer
from app.services.market_data_service import MarketDataService
from app.database import get_database
from app.services.redis_manager import redis_manager
from app.services.risk_engine import RiskEngine
from datetime import datetime, date, timedelta, time, timezone
from app.utils.timezone import to_ist

from typing import Dict, Optional
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams

from app.services.order_execution_service import OrderExecutionService
from app.services.audit_logger import AuditLogger
from app.services.ai_validator import AIValidator
from app.utils.logger import CustomLogger

# Extracted service modules (Phase 4 refactor)
from app.services.option_chain_manager import OptionChainManager
from app.services.position_manager import PositionManager
from app.services.crash_recovery_service import CrashRecoveryService
from app.services.market_data_recorder import AsyncMarketDataRecorder
from app.services.parquet_recorder import DuckDBParquetRecorder
from app.analyzer.filters import check_l2_dual_guard
from app.utils.clock import IClock, system_clock
from app.utils.memory_db import MemoryDatabaseMock

# Late-day protection constants (IST timezone)
NO_NEW_ENTRY_AFTER = "15:15"
FORCE_EXIT_ALL_AT = "15:20"
EOD_AUDIT_AT = "15:30"

class UserTrader:
    def __init__(self, user_id: str, access_token: str, config: dict, clock: Optional[IClock] = None):

        self.user_id = user_id
        self.access_token = access_token
        self.config = config
        self.clock = clock or system_clock
        self.ws_client = None
        self.market_data_service = MarketDataService(access_token)
        
        # Persistence isolation (In-memory DB and mock Redis during replay)
        is_replay_memory = config.get("PERSISTENCE_MODE") == "REPLAY_MEMORY" or access_token.startswith("REPLAY")
        self._memory_db = MemoryDatabaseMock() if is_replay_memory else None
        
        # Managers
        self.audit_log = AuditLogger(user_id)
        
        # Execution Service (Paper Trading by default if not specified)
        is_paper = config.get("PAPER_TRADING", True)
        self.execution_service = OrderExecutionService(access_token, paper_trading=is_paper, user_id=user_id)
        
        self.is_active = False
        self.bg_tasks = []
        
        # Managers
        total_capital = float(config.get("capital", 100000.0))
        max_risk_pct = float(config.get("risk_per_trade", 0.02))
        max_loss_pct = float(config.get("max_daily_loss", 0.05))
        
        self.risk_engine = RiskEngine(
            user_id, 
            total_capital=total_capital, 
            max_risk_per_trade_pct=max_risk_pct, 
            max_daily_loss_pct=max_loss_pct,
            clock=self.clock,
            in_memory=is_replay_memory
        )
        self.analyzer = TrendAnalyzer(user_id, config)
        self.ai_validator = AIValidator()
        self.active_trade: Optional[ActiveTradeContext] = None
        self.strike_metadata: Dict[str, dict] = {} # Full metadata for selection
        self.strike_map: Dict[str, str] = {} # "45000_CE" -> "NSE_FO|BANKNIFTY..."
        self._signal_lock = asyncio.Lock() # Lock to prevent duplicate orders from rapid ticks
        self._market_data_lock = asyncio.Lock() # Lock to serialize tick processing
        # Target Index (Default to Bank Nifty if not in config)
        self.target_symbol = self.config.get("target_symbol", "NSE_INDEX|Nifty Bank")
        self.last_spot_price = 0.0 # Used for Distance-Based Polling

        # SL Cooldown: After a stop-loss, block new entries for N minutes.
        # Phase 6 (ENABLE_DYNAMIC_COOLDOWN): escalates automatically based on
        # consecutive losses: 0 losses → 1 min, 1 loss → 3 min, 2+ losses → 5 min.
        # Falls back to fixed sl_cooldown_minutes when the flag is disabled.
        self.last_sl_time: Optional[datetime] = None
        self.sl_cooldown_minutes: int = int(self.config.get("sl_cooldown_minutes", 5))
        self.consecutive_losses: int = 0  # Phase 6 loss counter
        
        # Dynamic Lot Size
        if "Bank" in self.target_symbol:
            self.lot_size = 30
        elif "Nifty 50" in self.target_symbol:
            self.lot_size = 75
        else:
            self.lot_size = 1
            
        # Logging Setup
        self.logger = CustomLogger("Trader", debug_enabled=self.config.get("DEBUG_MODE", False))
        self.analyzer.logger.set_debug(self.config.get("DEBUG_MODE", False))
        
        # Async Sidecar Market Data Recorder (DuckDB Parquet / Redis Stream or Legacy JSONL)
        if self.config.get("USE_DUCKDB_PARQUET_RECORDER", True):
            self.recorder = DuckDBParquetRecorder(self.config, self.user_id)
        else:
            self.recorder = AsyncMarketDataRecorder(self.config, self.user_id)
        
        self.logger.info(f"Initialized Trader for {user_id} with Target Symbol: {self.target_symbol}")

    async def _get_database(self):
        """Return isolated in-memory DB in replay mode, or live MongoDB database."""
        if self._memory_db is not None:
            return self._memory_db
        return await get_database()

    async def on_market_data(self, message):
        """Callback from WebSocket"""
        async with self._market_data_lock:
            await self._on_market_data_internal(message)

    async def _on_market_data_internal(self, message):
        """Internal callback to handle market data sequentially"""
        try:
            # Advance simulation clock strictly per tick from recv_ts (if available)
            recv_ts = message.get("recv_ts")
            if recv_ts and hasattr(self.clock, "set_from_recv_ts"):
                self.clock.set_from_recv_ts(recv_ts)

            feeds = message.get("feeds", {})
            for instrument_key, feed in feeds.items():
                
                # Check if it's an Index or Option
                # Normalize key to PIPE format for consistency with Analyzer/Warmup
                instrument_key = instrument_key.replace(':', '|')
                is_index = "INDEX" in instrument_key
                
                # 1. Robust LTP Extraction from V3 SDK Nesting
                ltp = 0
                
                # Case A: Top-level LTPC (most common for pure price updates)
                if 'ltpc' in feed:
                    ltp = feed['ltpc'].get('ltp', feed['ltpc'].get('cp', 0))
                
                # Case B: Inside FullFeed (handle both SDK aliases 'ff' and 'fullFeed')
                ff = feed.get('ff', feed.get('fullFeed', {}))
                inner_ff = {}
                if 'indexFF' in ff:
                    inner_ff = ff['indexFF']
                elif 'marketFF' in ff:
                    inner_ff = ff['marketFF']
                
                if not ltp and inner_ff:
                    ltpc = inner_ff.get('ltpc', {})
                    ltp = ltpc.get('ltp', ltpc.get('cp', 0))
                
                # Case C: Inside OptionChain (handle both 'oc' and 'optionChain')
                oc = feed.get('oc', feed.get('optionChain', {}))
                if not ltp and oc:
                    ltpc = oc.get('ltpc', {})
                    ltp = ltpc.get('ltp', ltpc.get('cp', 0))
                
                if is_index and ltp > 0:
                    self.logger.debug(f"Received Index Tick: {instrument_key} @ {ltp}")
                elif ltp > 0:
                    # Update option price cache if it's in our strike metadata (O(1) lookup)
                    # This ensures PnL is calculated on live data, not stale 5-min snapshots
                    meta = self.strike_metadata.get(instrument_key)
                    if not meta:
                        # Fallback check by instrument_key value if keyed by label
                        meta = getattr(self, "_instrument_key_map", {}).get(instrument_key)
                    
                    if meta:
                        meta['ltp'] = ltp
                        
                        # Parse market depth quotes for all monitored options so pre-trade liquidity gating works
                        market_ff = ff.get('marketFF', {})
                        market_level = market_ff.get('marketLevel', {})
                        quotes = market_level.get('bidAskQuote', [])
                        if not quotes and oc:
                            oc_quote = oc.get('bidAskQuote')
                            if oc_quote:
                                quotes = [oc_quote] if isinstance(oc_quote, dict) else oc_quote
                        if quotes:
                            depth_list = []
                            for q in quotes:
                                if isinstance(q, dict):
                                    bp = float(q.get('bp') or q.get('bidPrice') or q.get('bid_price') or q.get('bidP') or q.get('price') or 0.0)
                                    bq = int(q.get('bq') or q.get('bidQ') or q.get('bidQuantity') or q.get('bid_qty') or q.get('quantity') or 0)
                                    ap = float(q.get('ap') or q.get('askPrice') or q.get('ask_price') or q.get('askP') or q.get('price') or 0.0)
                                    aq = int(q.get('aq') or q.get('askQ') or q.get('askQuantity') or q.get('ask_qty') or q.get('quantity') or 0)
                                else:
                                    bp = float(getattr(q, 'bp', getattr(q, 'bidPrice', getattr(q, 'bid_price', getattr(q, 'bidP', 0.0)))) or 0.0)
                                    bq = int(getattr(q, 'bq', getattr(q, 'bidQ', getattr(q, 'bidQuantity', getattr(q, 'bid_qty', 0)))) or 0)
                                    ap = float(getattr(q, 'ap', getattr(q, 'askPrice', getattr(q, 'ask_price', getattr(q, 'askP', 0.0)))) or 0.0)
                                    aq = int(getattr(q, 'aq', getattr(q, 'askQ', getattr(q, 'askQuantity', getattr(q, 'ask_qty', 0)))) or 0)
                                depth_list.append({'bp': bp, 'bq': bq, 'ap': ap, 'aq': aq})

                            if depth_list:
                                meta['depth'] = depth_list
                                top_ask_qty = sum(d['aq'] for d in depth_list[:5])
                                best_bp = depth_list[0]['bp'] if depth_list else 0.0
                                best_ap = depth_list[0]['ap'] if depth_list else 0.0
                                self.logger.debug(f"📊 [DEPTH_TICK] {instrument_key}: Best Bid=Rs.{best_bp:.2f} | Best Ask=Rs.{best_ap:.2f} | Top-5 Ask Qty={top_ask_qty}")
                
                if not ltp or ltp == 0:
                    # Only log skipping if we've tried all sources
                    self.logger.debug(f"Skipping {instrument_key}: Price is 0 (Market Closed or Initializing)")
                    continue
                
                # 2. Extract Candle Data for Analyzer (Usually in ff)
                candle = None
                target_ff = inner_ff if inner_ff else ff
                if 'marketOHLC' in target_ff:
                    ohlc_data = target_ff['marketOHLC'].get('ohlc', [])
                    if ohlc_data:
                        for c in ohlc_data:
                             # interval 'I1' for 1min, '1d' for daily
                             if c.get('interval') in ['I1', '1d']:
                                  # Safety check: Ensure all OHLC keys exist and are not None
                                  required_keys = ['open', 'high', 'low', 'close', 'ts']
                                  if not all(key in c and c[key] is not None for key in required_keys):
                                      self.logger.debug(f"Skipping incomplete candle data for {instrument_key}: {c}")
                                      continue

                                  aware_dt = datetime.fromtimestamp(int(c['ts']) / 1000, tz=timezone.utc)
                                  candle = {
                                      'timestamp': to_ist(aware_dt).replace(tzinfo=None),
                                      'open': float(c['open']),
                                      'high': float(c['high']),
                                      'low': float(c['low']),
                                      'close': float(c['close']),
                                      'volume': float(c.get('volume', 0))
                                  }
                                  if c.get('interval') == 'I1': break # Prefer 1min
                
                # Dynamic Polling Trigger
                if is_index and ltp > 0:
                    if self.last_spot_price == 0.0:
                        self.last_spot_price = ltp
                    elif abs(ltp - self.last_spot_price) > 150:
                        self.last_spot_price = ltp
                        # Trigger chain update eagerly without waiting for the 5-min loop in live trading
                        if not self.access_token.startswith("REPLAY"):
                            self.logger.info(f"Price moved significantly (LTP: {ltp}). Triggering Option Chain Refresh.")
                            asyncio.create_task(self._refresh_option_chain_eagerly())
                
                # 1. Manage Active Trade (If any)
                if self.active_trade and candle and instrument_key == self.target_symbol:
                     ist_time = to_ist(candle['timestamp']).time()
                     
                     # FORCE_EXIT_ALL_AT check
                     h_exit, m_exit = map(int, FORCE_EXIT_ALL_AT.split(":"))
                     if ist_time >= time(h_exit, m_exit):
                         self.logger.mandatory(
                             f"⏳ Late-day cutoff reached ({ist_time.strftime('%H:%M:%S')} IST). "
                             f"Forcing exit of active trade {self.active_trade.trade.id}!"
                         )
                         # Reject/Cancel pending entry order if it was not filled
                         try:
                             await self.execution_service.cancel_order(self.active_trade.entry_order_id)
                         except Exception as cancel_ex:
                             self.logger.warning(f"Failed to cancel entry order {self.active_trade.entry_order_id}: {cancel_ex}")
                             
                         actions = {"action": "EXIT_ALL", "reason": "LATE_DAY_CUTOFF", "price": ltp}
                     else:
                         # Check Momentum Exit first
                         state = self.analyzer._get_state(instrument_key)
                         current_candles = state.candles.copy() if state else []
                         if current_candles and current_candles[-1]['timestamp'] == candle['timestamp']:
                             current_candles[-1] = candle
                         else:
                             current_candles.append(candle)
                             
                         is_momentum_exit = self.analyzer.check_momentum_exit(self.active_trade.trade.trade_type, current_candles)
                         
                         if is_momentum_exit:
                             self.logger.mandatory(f"🔥 MOMENTUM EXIT TRIGGERED for {self.active_trade.trade.symbol}!")
                             actions = {"action": "EXIT_ALL", "reason": "MOMENTUM_REVERSAL", "price": ltp}
                         else:
                             # Use candle high/low for accurate trailing ATR stops
                             actions = self.active_trade.update(
                                 current_price=ltp, 
                                 high=candle['high'], 
                                 low=candle['low']
                             )
                     
                     if actions:
                        self.logger.info(f"Trade Update ({self.user_id}): {actions}")
                        
                        if "update_sl" in actions:
                            # Update SL Order logic (simulated or real modifiers)
                            pass
                            
                        if "partial_exit" in actions:
                            # Execute Partial Exit Order
                            raw_partial_qty = self.active_trade.trade.quantity * actions["partial_exit"]
                            partial_lots = round(raw_partial_qty / self.lot_size)
                            partial_qty = int(partial_lots * self.lot_size)
                            
                            if partial_qty > 0:
                                self.logger.mandatory(f"Triggering PARTIAL EXIT for {partial_qty} lots.")
                                exit_resp = await self.execution_service.place_order(
                                    instrument_key=self.active_trade.trade.symbol, 
                                    transaction_type="SELL", 
                                    quantity=partial_qty,
                                    order_type="MARKET",
                                    tag="PARTIAL_EXIT"
                                )
                                
                                # Reduce active quantity
                                self.active_trade.trade.quantity -= partial_qty
                                
                                # Optional: Calculate partial PnL and save a trade record for the partial exit, 
                                # but for now we just reduce the quantity of the active trade so the final exit is smaller.
                                self.logger.info(f"Partial Exit placed. Remaining quantity: {self.active_trade.trade.quantity}")
                            else:
                                skipped_reason = (
                                    f"calculated partial quantity {raw_partial_qty:.1f} is less than "
                                    f"minimum lot size of {self.lot_size}"
                                )
                                self.logger.mandatory(
                                    f"🔒 [PROFIT_LOCK] Single-lot position (qty={self.active_trade.trade.quantity}): "
                                    f"Virtual profit lock activated at +1.2 ATR milestone. SL ratcheted to profit zone."
                                )
                                self.logger.debug(
                                    f"[PARTIAL_EXIT_AUDIT] partial_exit_skipped_reason='{skipped_reason}'"
                                )
                            
                        if actions.get("action") == "EXIT_ALL":
                            reason = actions.get("reason")
                            price = actions.get("price")
                            
                            # Execute Exit Order
                            exit_resp = await self.execution_service.place_order(
                                instrument_key=self.active_trade.trade.symbol, 
                                transaction_type="SELL", 
                                quantity=self.active_trade.trade.quantity,
                                order_type="MARKET",
                                tag="EXIT"
                            )
                            
                            # Calculate PnL using ACTUAL OPTION PRICE
                            # Priority 1: Fetch live LTP from REST API (ground truth at exit moment)
                            exit_option_price = 0.0
                            ltp_source = "LIVE_LTP"
                            ltp_age_seconds = 0.0
                            
                            if not self.access_token.startswith("REPLAY"):
                                try:
                                    exit_option_price = await self.market_data_service.get_market_status(
                                        self.active_trade.trade.symbol
                                    )
                                    if exit_option_price > 0:
                                        self.logger.info(f"[EXIT] Live LTP fetched for {self.active_trade.trade.symbol}: {exit_option_price}")
                                        ltp_source = "LIVE_LTP"
                                        ltp_age_seconds = 0.0
                                except Exception as ltp_ex:
                                    self.logger.warning(f"[EXIT] Live LTP fetch failed: {ltp_ex}. Falling back to cache.")

                            # Priority 2: Cached LTP from WebSocket strike_metadata
                            if exit_option_price == 0:
                                meta = self.strike_metadata.get(self.active_trade.trade.symbol)
                                if meta and meta.get('ltp', 0) > 0:
                                    exit_option_price = meta.get('ltp', 0)
                                    last_update = meta.get('last_update_time')
                                    ltp_source = "CACHED_LTP"
                                    ltp_age_seconds = (self.clock.now() - last_update).total_seconds() if last_update else 0.0
                                    self.logger.warning(
                                        f"[EXIT] Using cached LTP for {self.active_trade.trade.symbol}: "
                                        f"{exit_option_price} (Age: {ltp_age_seconds:.2f}s)"
                                    )
                                else:
                                    for label, m in self.strike_metadata.items():
                                        if m.get('instrument_key') == self.active_trade.trade.symbol and m.get('ltp', 0) > 0:
                                            exit_option_price = m.get('ltp', 0)
                                            last_update = m.get('last_update_time')
                                            ltp_source = "CACHED_LTP"
                                            ltp_age_seconds = (self.clock.now() - last_update).total_seconds() if last_update else 0.0
                                            self.logger.warning(
                                                f"[EXIT] Using cached LTP for {self.active_trade.trade.symbol}: "
                                                f"{exit_option_price} (Age: {ltp_age_seconds:.2f}s)"
                                            )
                                            break

                            # Priority 3: Use entry price as last resort (0 PnL is better than wrong PnL)
                            if exit_option_price == 0 or exit_option_price > 10000:
                                self.logger.warning(f"[EXIT] Could not get valid option LTP for {self.active_trade.trade.symbol}. Using entry price — PnL will be 0.")
                                exit_option_price = self.active_trade.entry_price
                                ltp_source = "ENTRY_FALLBACK"
                                ltp_age_seconds = 999.0

                            entry = self.active_trade.entry_price
                            # For Long CALL or Long PUT, PnL = (Exit - Entry) * Qty
                            pnl_amt = float((exit_option_price - entry) * self.active_trade.trade.quantity)

                            # Sanity check: STOP_LOSS on PUT/CALL means the market moved against us
                            # so the option MUST have lost value → PnL should be <= 0
                            trade_type = self.active_trade.trade.trade_type
                            trade_type = trade_type.name if hasattr(trade_type, "name") else str(trade_type)
                            if reason == "STOP_LOSS" and pnl_amt > 0:
                                self.logger.warning(
                                    f"[EXIT] ⚠️ Sanity check FAILED: STOP_LOSS exit on {trade_type} shows PROFIT "
                                    f"(entry={entry}, exit={exit_option_price}, pnl={pnl_amt:.2f}). "
                                    f"Exit price is likely stale. Forcing PnL to use entry price (0 loss recorded)."
                                )
                                # Stale price detected — record 0 to avoid corrupting daily PnL stats
                                # (better to be conservative than show phantom profits)
                                exit_option_price = self.active_trade.entry_price
                                pnl_amt = 0.0
                            
                            await self.risk_engine.record_trade(pnl_amt)
                            
                            # Update Persistence
                            self.active_trade.trade.status = TradeStatus.CLOSED
                            self.active_trade.trade.exit.time = self.clock.now()
                            self.active_trade.trade.exit.price = float(exit_option_price)
                            self.active_trade.trade.exit.order_id = exit_resp.get("data", {}).get("order_id")
                            self.active_trade.trade.exit.reason = reason
                            self.active_trade.trade.exit.ltp_source = ltp_source
                            self.active_trade.trade.exit.ltp_age_seconds = float(ltp_age_seconds)
                            self.active_trade.trade.pnl.absolute = float(pnl_amt)
                            
                            db = await self._get_database()
                            await db.trades.update_one(
                                {"id": self.active_trade.trade.id},
                                {"$set": self.active_trade.trade.model_dump()},
                                upsert=True
                            )
                            
                            self.logger.mandatory(f"EXIT Trade CLOSED ({reason}) PnL: {pnl_amt} | OrderID: {exit_resp.get('data', {}).get('order_id')}")

                            # Start SL cooldown timer to prevent immediate re-entry
                            if reason == "STOP_LOSS" or pnl_amt < 0:
                                self.last_sl_time = self.clock.now()
                                self.consecutive_losses += 1

                                # Phase 6: compute dynamic cooldown duration (20m on 2+ losses, 5m on 1 loss)
                                if self.config.get("ENABLE_DYNAMIC_COOLDOWN", False):
                                    if self.consecutive_losses >= 2:
                                        effective_cooldown = 20
                                    elif self.consecutive_losses == 1:
                                        effective_cooldown = 5
                                    else:
                                        effective_cooldown = 1
                                else:
                                    effective_cooldown = self.sl_cooldown_minutes

                                cooldown_end = self.last_sl_time + timedelta(minutes=effective_cooldown)
                                self.logger.mandatory(
                                    f"🕐 SL Cooldown STARTED — {effective_cooldown} min "
                                    f"(consec_losses={self.consecutive_losses}) "
                                    f"until {cooldown_end.strftime('%H:%M:%S')}"
                                )
                            elif pnl_amt > 0:
                                # Winning trade — reset the consecutive loss counter
                                self.consecutive_losses = 0

                            self.active_trade = None
                     
                     continue
                      
                # End-of-Day Open-Trade Audit check
                if candle and instrument_key == self.target_symbol:
                    ist_time = to_ist(candle['timestamp']).time()
                    h_audit, m_audit = map(int, EOD_AUDIT_AT.split(":"))
                    if ist_time >= time(h_audit, m_audit):
                        if not getattr(self, 'eod_audit_done', False):
                            self.eod_audit_done = True
                            self.logger.info("Executing End-of-Day Open-Trade Audit...")
                            if self.active_trade:
                                self.logger.critical(
                                    f"[AUDIT] 🚨 CRITICAL WARNING: Active trade {self.active_trade.trade.id} "
                                    f"({self.active_trade.trade.symbol}) remains in status {self.active_trade.trade.status} "
                                    f"at market close (15:30 IST)!"
                                )
                            db = await self._get_database()
                            today_start = datetime.combine(candle['timestamp'].date(), datetime.min.time())
                            cursor = db.trades.find({
                                "user_id": self.user_id,
                                "created_at": {"$gte": today_start},
                                "status": {"$ne": TradeStatus.CLOSED}
                            })
                            unclosed = await cursor.to_list(length=100)
                            if unclosed:
                                for ut in unclosed:
                                    if self.active_trade and ut.get('id') == self.active_trade.trade.id:
                                        continue
                                    self.logger.critical(
                                        f"[AUDIT] 🚨 CRITICAL WARNING: Trade {ut.get('id')} ({ut.get('symbol')}) "
                                        f"remains in status {ut.get('status')} at market close (15:30 IST)!"
                                    )

                # 2. Analyze for New Signals
                if is_index:
                    if candle:
                        self.logger.debug(f"🔍 Analyzing {instrument_key} for signals (T={candle['timestamp'].strftime('%H:%M:%S')})...")
                        start_time = datetime.now()
                        # Offload heavy pandas/TA calculations to a separate thread to unblock the asyncio event loop
                        signal = await asyncio.to_thread(self.analyzer.process_tick, instrument_key, candle, True)
                        latency_ms = (datetime.now() - start_time).total_seconds() * 1000
                        
                        if signal:
                            # Log Signal for Audit
                            db = await self._get_database()
                            signal_record = {
                                "user_id": self.user_id,
                                "timestamp": self.clock.now(),
                                "instrument": instrument_key,
                                "candle": candle,
                                "signal_data": signal,
                                "latency_ms": latency_ms
                            }
                            insert_result = await db.signals.insert_one(signal_record)
                            signal["signal_id"] = str(insert_result.inserted_id) # Attach DB ID
                            
                            if signal.get("signal") in ["BUY_CALL", "BUY_PUT"]:
                                await self.handle_signal(signal)
                    else:
                        self.logger.debug(f"Skipping {instrument_key}: No OHLC candle data in this tick.")

        except Exception as e:
            self.logger.exception("Error in on_market_data")

    async def handle_signal(self, signal: dict):
        """Callback when trend_analyzer finds a setup"""
        async with self._signal_lock:
            if self.active_trade: return

        # SL Cooldown Check: block re-entry for the computed cooldown window
        if self.last_sl_time is not None:
            elapsed_min = (self.clock.now() - self.last_sl_time).total_seconds() / 60

            if self.config.get("ENABLE_DYNAMIC_COOLDOWN", False):
                if self.consecutive_losses >= 2:
                    effective_cooldown = 20
                elif self.consecutive_losses == 1:
                    effective_cooldown = 5
                else:
                    effective_cooldown = 1
            else:
                effective_cooldown = self.sl_cooldown_minutes

            if elapsed_min < effective_cooldown:
                remaining = effective_cooldown - elapsed_min
                self.logger.mandatory(
                    f"🚫 Signal REJECTED (SL Defensive Cooldown {effective_cooldown}m): {signal['signal']} | "
                    f"{remaining:.1f} min remaining | Setup: {signal.get('setup', '?')}"
                )
                return

            # Post-Drawdown High-Conviction Gate: Require Score >= 9 when recovering from 2+ consecutive losses
            if self.consecutive_losses >= 2 and signal.get("score", 0) < 9:
                self.logger.mandatory(
                    f"🚫 Signal REJECTED (Post-Drawdown High-Conviction Gate): Score={signal.get('score')} < 9 "
                    f"required after {self.consecutive_losses} consecutive losses | Setup: {signal.get('setup', '?')}"
                )
                return

        # Risk Check
        can_trade, reason = await self.risk_engine.can_trade()
        if not can_trade:
             self.logger.mandatory(f"Signal REJECTED (Risk): {signal['signal']} | Reason: {reason}")
             return
             
        # AI Validation (Optional)
        if self.config.get("USE_AI_VALIDATION", False):
            self.logger.info(f"[AI] Requesting Validation for {signal['signal']}...")
            # Prepare context for AI
            symbol_index = self.target_symbol 
            state = self.analyzer._get_state(symbol_index)
            
            # Enrich context with PCR Trend and 5m Bias
            pcr_trend = self.analyzer.analyze_oi_trends(state)
            recent = state.candles[-20:] if state else []
            
            # Calculate 5m Bias (EMA21)
            df_5m = self.analyzer.resample_to_5min(state.candles)
            ema_bias_5m = "NEUTRAL"
            if not df_5m.empty and len(df_5m) > 21:
                df_5m['ema21'] = df_5m.ta.ema(length=21)
                last_5m = df_5m.iloc[-1]
                if pd.notna(last_5m['ema21']):
                    ema_bias_5m = "BULLISH" if last_5m['close'] > last_5m['ema21'] else "BEARISH"

            ai_context = {
                "instrument": "Bank Nifty",
                "signal_data": signal,
                "recent_candles": [
                    {"time": c['timestamp'].strftime("%H:%M"), "c": c['close'], "v": c['volume']} 
                    for c in recent
                ],
                "adx": signal.get('adx'),
                "pcr": state.pcr,
                "pcr_trend": pcr_trend,
                "ema_bias_5m": ema_bias_5m,
                "pattern": signal.get('setup')
            }
            
            is_ok, ai_reason = await self.ai_validator.validate_signal(ai_context)
            if not is_ok:
                await self.audit_log.log("AI_SIGNAL_VETO", level="WARN", details={
                    "signal": signal,
                    "reason": ai_reason
                })
                return
            else:
                self.logger.info(f"[AI_PASS] AI Approved signal: {ai_reason}")
        
        # 1. Identify Option Strike (Delta-based selection)
        confidence = signal.get('confidence', 5)
        option_type = "CE" if "CALL" in signal['signal'] else "PE"
        
        # Target Delta: 
        # Constant 0.65 for Bank Nifty Scalping to maximize spot-delta tracking
        target_delta = 0.65
        
        strike_key = None
        strike_label = "ATM"
        
        if self.strike_metadata:
            # Finding the strike closest to target_delta
            best_diff = 1.0
            for label, details in self.strike_metadata.items():
                if not isinstance(details, dict):
                    continue
                if details.get('type') == option_type:
                    delta_raw = details.get('delta')
                    if delta_raw is None or delta_raw == 0:
                        continue # Missing or 0 delta, skip smart matching and use fallback

                    delta = abs(delta_raw)
                    diff = abs(delta - target_delta)
                    if diff < best_diff:
                        best_diff = diff
                        strike_key = details['instrument_key']
                        strike_label = label
            
            if strike_key:
                self.logger.info(f"Delta Selection: Selected {strike_label} for target delta {target_delta} (Actual: {abs(self.strike_metadata[strike_label].get('delta', 0)):.2f})")

        # Fallback to rounding if smart selection fails
        if not strike_key:
            base_strike = round(signal['entry_price'] / 100) * 100
            # Determine offset based on confidence
            offset = 0 if confidence >= 7 else 1
            if option_type == "CE":
                target_strike = base_strike + (offset * 100)
            else:
                target_strike = base_strike - (offset * 100)
            
            strike_label = f"{target_strike}_{option_type}"
            strike_key = self.strike_map.get(strike_label)
            self.logger.info(f"Fallback Selection: Selected {strike_label} via rounding.")

        instrument_key_to_trade = self.strike_map.get(strike_label) # Use the final strike_label to get the instrument_key

        # Fallback: if chosen strike not in map, try ATM directly
        if not instrument_key_to_trade and offset != 0: # offset might not be defined if delta selection was successful
            self.logger.mandatory(f"[STRIKE] OTM strike {strike_key} not in map, falling back to ATM")
            base_strike = round(signal['entry_price'] / 100) * 100 # Redefine base_strike for fallback
            target_strike = base_strike
            strike_key = f"{target_strike}_{option_type}"
            strike_label = "ATM(fallback)"
            instrument_key_to_trade = self.strike_map.get(strike_key)

        if not instrument_key_to_trade:
            self.logger.error(f"Strike {strike_key} NOT FOUND in strike map. Aborting Trade.")
            return

        # --- Depth & Spread Gating Filter ---
        if self.config.get("ENABLE_DEPTH_GATING", False):
            meta = self.strike_metadata.get(strike_label)
            if meta:
                depth = meta.get('depth', [])
                if not depth:
                    if self.config.get("REQUIRE_DEPTH_TO_ENTER", False):
                        self.logger.mandatory(f"[BLOCKED] Signal REJECTED (Depth): No Market Depth data available for {strike_label}")
                        return
                    else:
                        self.logger.debug(f"[DEPTH] No depth quotes available for {strike_label}, proceeding with LTP-based execution")
                else:
                    # 1. Spread Check
                    best_bid = depth[0]['bp']
                    best_ask = depth[0]['ap']
                    spread = best_ask - best_bid
                    max_spread = self.config.get("MAX_SPREAD_WIDTH", 5.0)
                    if best_bid > 0 and best_ask > 0 and spread > max_spread:
                        self.logger.info(f"[ANALYSIS] NEUTRAL | blocked_by_wide_spread | setup={signal.get('setup')} | direction={signal.get('signal')} | price={signal.get('entry_price', 0.0):.2f} | atr={signal.get('atr', 0.0):.2f}")
                        self.logger.mandatory(f"[BLOCKED] Signal REJECTED (Spread): blocked_by_wide_spread for {strike_label} (Spread: Rs.{spread:.2f} > Max: Rs.{max_spread:.2f})")
                        return
                    
                    # 2. Liquidity (Depth Qty) Check
                    min_depth_qty = self.config.get("MIN_DEPTH_QTY", 30)
                    cumulative_qty = sum(level['aq'] for level in depth[:5])
                    
                    self.logger.mandatory(
                        f"📊 [DEPTH_AUDIT] {strike_label} | Best Bid: Rs.{best_bid:.2f} | Best Ask: Rs.{best_ask:.2f} | "
                        f"Spread: Rs.{spread:.2f} | 5-Level Ask Qty: {cumulative_qty} | Min Req: {min_depth_qty}"
                    )

                    if cumulative_qty < min_depth_qty:
                        self.logger.info(f"[ANALYSIS] NEUTRAL | blocked_by_thin_depth | setup={signal.get('setup')} | direction={signal.get('signal')} | price={signal.get('entry_price', 0.0):.2f} | atr={signal.get('atr', 0.0):.2f}")
                        self.logger.mandatory(f"[BLOCKED] Signal REJECTED (Depth): blocked_by_thin_depth for {strike_label} (Depth: {cumulative_qty} < Min: {min_depth_qty})")
                        return

        # --- Level-2 Dual Guard Filter (Spread < ₹3.50 + Imbalance > +0.15) ---
        if self.config.get("ENABLE_L2_DUAL_GUARD", False):
            meta = self.strike_metadata.get(strike_label)
            if meta:
                l2_passed, l2_reason = check_l2_dual_guard(meta, self.config, setup_name=signal.get('setup', 'VWAP_BOUNCE'))
                if not l2_passed:
                    self.logger.info(f"[ANALYSIS] NEUTRAL | {l2_reason} | setup={signal.get('setup')} | direction={signal.get('signal')}")
                    self.logger.mandatory(f"[BLOCKED] Signal REJECTED (L2 Dual Guard): {l2_reason} for {strike_label}")
                    return

        # 2. Place Broker Order
        base_lots = self.config.get("lots", 1)
        size_multiplier = signal.get("size_multiplier", 1.0)
        lots = base_lots * size_multiplier

        # Validate: fractional lots produce sub-lot quantities (e.g. 0.5 × 30 = 15)
        # Always round UP to the nearest full lot so we never trade a broken lot.
        raw_qty = lots * self.lot_size
        import math
        full_lots = max(1, math.ceil(raw_qty / self.lot_size))  # minimum 1 lot
        qty = int(full_lots * self.lot_size)

        # Sizing Audit Logging
        rounding_applied = qty != int(raw_qty)
        requested_qty = int(raw_qty)
        actual_qty = qty
        effective_size_multiplier = float(qty / (base_lots * self.lot_size))
        self.logger.mandatory(
            f"[SIZING_AUDIT] requested_size_multiplier={size_multiplier:.2f} | "
            f"requested_qty={requested_qty} | actual_qty={actual_qty} | "
            f"effective_size_multiplier={effective_size_multiplier:.2f} | "
            f"rounding_applied={rounding_applied}"
        )

        if qty != int(raw_qty):
            self.logger.warning(
                f"[ORDER] 'lots' config value ({lots}) produced {int(raw_qty)} qty "
                f"(not a full lot of {self.lot_size}). Rounded to {full_lots} lot(s) → qty={qty}."
            )

        self.logger.mandatory(f"[ORDER] Quantity={qty} ({full_lots} lot × {self.lot_size} qty/lot) for {self.target_symbol}")
        txn_type = "BUY"

        self.logger.mandatory(f"SIGNAL: {signal['signal']} | IndexPrice: {signal['entry_price']:.2f} | Strike: {strike_key} ({strike_label}) | Score: {confidence}")
        
        # Execute (Slippage Protection: Use Limit Order with 2% buffer instead of strict MARKET)
        # Entry price is from the Index signal. Our actual option LTP might be different. 
        # We need the option's LTP to calculate the limit properly.
        option_ltp = self.strike_metadata.get(strike_label, {}).get('ltp', 0)
        limit_price = 0.0
        if option_ltp > 0:
            limit_price = round(option_ltp * 1.02, 1) # 2% max slippage
            order_type = "LIMIT"
        else:
            order_type = "MARKET" # Fallback if no option LTP available

        order_resp = await self.execution_service.place_order(
            instrument_key=instrument_key_to_trade, 
            transaction_type=txn_type,
            quantity=qty,
            order_type=order_type,
            price=limit_price,
            tag="ENTRY"
        )
        print(f"order responce {order_resp}")
        
        if order_resp.get("status") == "error":
            print(f"order_resp : {order_resp}")
            print(f"[ERROR] Order Execution Failed: {order_resp.get('message')}")
            return

        order_id = order_resp.get("data", {}).get("order_id")
        
        # New: Log actual Option Execution LTP for the parser
        self.logger.mandatory(f"EXECUTION_LTP: {instrument_key_to_trade} @ {option_ltp if option_ltp > 0 else 'MARKET'}")
        
        # 3. Create Virtual Trade Wrapper
        trade_type = TradeType.CALL if "CALL" in signal['signal'] else TradeType.PUT
        v_trade = VirtualTrade(
            user_id=self.user_id,
            symbol=instrument_key_to_trade,
            label=strike_label, # Store human readable strike (e.g. 55000_PE)
            trade_type=trade_type,
            quantity=qty,
            mode="PAPER" if self.config.get("PAPER_TRADING", True) else "LIVE",
            status=TradeStatus.SUBMITTED,
            entry=TradeEntry(
                price=option_ltp if option_ltp > 0 else limit_price,
                order_id=order_id,
                time=signal.get('timestamp'),
                signal_id=signal.get('signal_id'),
                index_price=signal['entry_price']
            ),
            risk_params=RiskParams(
                initial_sl=signal['stop_loss'],
                trailing_sl=signal['stop_loss'],
                target=signal['target']
            )
        )
        
        # 4. Create Context
        self.active_trade = ActiveTradeContext(
            v_trade,
            atr=signal['atr'],
            sl=signal['stop_loss'],
            target=signal['target'],
            entry_order_id=order_id
        )
        
        # Save Initial Trade to DB
        db = await self._get_database()
        await db.trades.insert_one(v_trade.model_dump())
        
        print(f"[OK] Trade Initialized (Order {order_id})")

    async def _initialize_or_refresh_option_chain(self):
        """Unified method to fetch option chain, update strikes, and manage WebSocket subscriptions."""
        if self.access_token.startswith("REPLAY"):
            return

        symbol_index = self.target_symbol
        step = 100 if "Bank" in symbol_index else 50
        
        # Normalize key to be safe
        symbol_index_norm = self.market_data_service.normalize_instrument_key(symbol_index)
        
        # 1. Get Spot Price to identify ATM
        market_status = await self.market_data_service.get_market_status(symbol_index_norm)
        if not market_status or market_status == 0:
            # Fallback: Get from last processed candle if LTP API is failing/slow
            state = self.analyzer._get_state(symbol_index)
            if state and state.candles:
                market_status = state.candles[-1]['close']
                print(f"[INFO] LTP API returned 0. Using fallback from last candle: {market_status}")
            else:
                raise ValueError(f"Market Status for {symbol_index_norm} is 0 and no fallback available.")
        
        # 2. Fetch Option Chain (Current Expiry)
        expiry = await self.market_data_service.get_next_expiry(symbol_index_norm)
        
        # Fetch chain
        chain_data = await self.market_data_service.fetch_option_chain(symbol_index_norm, expiry)
        
        # 3. Extract Strikes & PCR
        sub_keys, metadata = self.market_data_service.extract_target_strikes(
            chain_data, market_status, step=step
        )
        
        # Debug: If chain has data but we subscribed to 0, show what's available
        if not sub_keys and chain_data.get('data'):
            avail = [str(x['strike_price']) for x in chain_data['data'][:5]]
            print(f"[DEBUG] Chain found but no strikes near {market_status}. Available: {', '.join(avail)}...")
        
        # Update local strike map
        old_metadata = self.strike_metadata.copy()
        self.strike_metadata = metadata.get('strikes', {})
        
        # Preserve active trade's symbol in metadata so we don't lose its LTP updates
        if self.active_trade and self.active_trade.trade.label:
            active_label = self.active_trade.trade.label
            active_key = self.active_trade.trade.symbol
            if active_label not in self.strike_metadata:
                self.logger.info(f"Preserving active trade strike {active_label} in metadata")
                if active_label in old_metadata:
                    self.strike_metadata[active_label] = old_metadata[active_label]
                else:
                    trade_type = self.active_trade.trade.trade_type
                    self.strike_metadata[active_label] = {
                        "instrument_key": active_key,
                        "ltp": self.active_trade.trade.entry.price or 0,
                        "type": trade_type.name if hasattr(trade_type, "name") else str(trade_type)
                    }
                if active_key not in sub_keys:
                    sub_keys.append(active_key)

        for skey, sval in self.strike_metadata.items():
            self.strike_map[skey] = sval['instrument_key']
        
        pcr = metadata.get('pcr', 0)
        total_call_oi = metadata.get('total_call_oi', 0)
        total_put_oi = metadata.get('total_put_oi', 0)
        
        print(f"[MARKET] Spot={market_status} | PCR={pcr:.2f} | Subs={len(sub_keys)}")
        
        # 4. Update Context in Analyzer Instance
        self.analyzer.update_context(
            symbol_index, 
            pcr=pcr,
            oi_data={
                "timestamp": self.clock.now(),
                "pcr": pcr,
                "call_oi": total_call_oi,
                "put_oi": total_put_oi
            }
        )
        
        # 5. Update WebSocket Subscriptions
        all_keys = [symbol_index] + sub_keys
        if self.ws_client:
            if self.ws_client.is_connected:
                self.ws_client.subscribe(all_keys, mode="full")
            else:
                print(f"[WARN] WebSocket for {self.user_id} not connected. Skipping subscription update.")
        
        # 6. Save Market Snapshot (Detailed)
        state = self.analyzer._get_state(symbol_index)
        if state:
            db = await self._get_database()
            snapshot = {
                "user_id": self.user_id,
                "timestamp": self.clock.now(),
                "symbol": symbol_index,
                "pcr": float(pcr),
                "spot_price": float(market_status),
                "cpr": state.cpr if state.cpr.get('pivot', 0) > 0 else None,
                "indicators": state.last_indicators,
                "rejection_reason": state.last_rejection_reason
            }
            
            # Add current VWAP if available
            if state.vwap['cum_vol'] > 0:
                 snapshot["indicators"]["vwap"] = float(state.vwap['cum_pv'] / state.vwap['cum_vol'])

            await db.snapshots.insert_one(snapshot)

    async def _refresh_option_chain_eagerly(self):
        """Helper to force an early refresh of the option chain due to sudden price movement."""
        self.logger.info("Eager Option Chain Refresh Triggered.")
        try:
            await self._initialize_or_refresh_option_chain()
        except Exception as e:
            self.logger.exception("Error in eager option chain refresh")

    async def update_option_chain_loop(self):
        """Periodic task to fetch Option Chain and update subscriptions"""
        print(f"[INFO] Starting Option Chain Loop for {self.target_symbol}")
        
        while self.is_active:
            try:
                await self._initialize_or_refresh_option_chain()
                # Wait 5 minutes
                await asyncio.sleep(300)
            except Exception as e:
                self.logger.exception("Option Chain Loop Error")
                await asyncio.sleep(60)

    async def start(self):
        """Start trading for this user"""
        if self.is_active:
            return
        
        print(f"[START] Starting trading for user {self.user_id} (Target: {self.target_symbol})")
        self.is_active = True
        await self.audit_log.log("TRADING_SESSION_START", details=self.config)
        
        # 0. Canonical Key Discovery (Auth Source)
        # Only discover the target symbol to minimize overhead
        target_name = self.target_symbol.split("|")[-1] if "|" in self.target_symbol else self.target_symbol
        await self.market_data_service.discover_canonical_keys([target_name])
        
        # Start Async Sidecar Market Data Recorder (if enabled)
        loop = asyncio.get_running_loop()
        self.recorder.start(loop)

        # Initialize WebSocket for this user
        # Pass callback & recorder sidecar tap
        self.ws_client = UpstoxWebSocket(
            self.access_token, 
            self.user_id, 
            self.config,
            on_data_callback=self.on_market_data,
            recorder=self.recorder
        )
        # After a reconnect, immediately refresh option chain + re-subscribe
        # instead of waiting up to 5 minutes for the next loop cycle
        self.ws_client.on_reconnect_callback = self._refresh_option_chain_eagerly
        
        # 0.5 CRASH RECOVERY: Resume Open Trades
        try:
            db = await self._get_database()
            today_start = datetime.combine(self.clock.now().date(), datetime.min.time())
            open_trade_data = await db.trades.find_one({
                "user_id": self.user_id, 
                "status": {"$nin": [TradeStatus.CLOSED, TradeStatus.REJECTED, TradeStatus.CANCELLED, TradeStatus.ERROR]},
                "created_at": {"$gte": today_start}
            }, sort=[("created_at", -1)])
            if open_trade_data:
                self.logger.mandatory(f"CRASH RECOVERY: Found active trade for {self.user_id}. Restoring context...")
                
                # Reconstruct Trade object from DB dictionary
                # Using model_validate allows us to pass a raw dict and get a validated BaseModel back
                recovered_trade = VirtualTrade.model_validate(open_trade_data)
                
                # Reconstruct context
                self.active_trade = ActiveTradeContext(
                    recovered_trade,
                    atr=recovered_trade.risk_params.initial_sl if recovered_trade.risk_params.initial_sl else 100, # Fallback ATR if not stored
                    sl=recovered_trade.risk_params.trailing_sl,
                    target=recovered_trade.risk_params.target,
                    entry_order_id=recovered_trade.entry.order_id,
                    target_action=self.config.get("TARGET_ACTION", "TRAIL")
                )
                
                # Make sure the instrument key is populated in the strike map if missing
                self.strike_map[recovered_trade.symbol] = recovered_trade.symbol
                
                self.logger.info(f"Successfully recovered active trade {recovered_trade.id} for {recovered_trade.symbol}. Resuming Trailing SL at {self.active_trade.current_sl}")
        except Exception as e:
            self.logger.exception(f"CRASH RECOVERY Failed: {e}")

        # 1. Warmup with Historical Data (Index Only)
        try:
             symbol_index = self.target_symbol 
             print(f"[WAIT] Warming up indicators for {symbol_index}...")
             history = await self.market_data_service.fetch_historical_data(symbol_index, "1minute", days=10)
             if history:
                 # Populate Analyzer state
                 state = self.analyzer._get_state(symbol_index)
                 # We need to process them one by one to build VWAP/EMA state correctly 
                 # OR just load them if logic supports bulk load (Our current logic processes tick by tick)
                 # Better to batch load into candles list and run a bulk calc? 
                 # Current TrendAnalyzer.process_tick calculates dataframe from state.candles list.
                 # So we just need to set the list.
                 state.candles = history
                 # We also need to init VWAP. 
                 # Simplified: Just calculating VWAP from last day would be enough or let it build up.
                 # Ideally, we loop through today's candles to build accumulation.
                 today = self.clock.now().date()
                 todays_candles = [c for c in history if c['timestamp'].date() == today]
                 for c in todays_candles:
                     self.analyzer._calculate_vwap(state, c)
                     
                 print(f"[OK] Warmup Complete. Loaded {len(history)} candles.")
        except Exception as e:
             print(f"[WARN] Warmup Failed: {e}")
        
        # 1.5 Synchronous Initial Option Chain Load (Fixes startup race condition)
        try:
             self.logger.info("Performing initial option chain fetch synchronously...")
             await self._initialize_or_refresh_option_chain()
             self.logger.info("Initial option chain fetched successfully. Strike map is ready.")
        except Exception as e:
             self.logger.error(f"Initial option chain fetch failed: {e}")

        # Start WebSocket in background task
        ws_task = asyncio.create_task(self.ws_client.start())
        self.bg_tasks.append(ws_task)
        
        # Start Option Chain Loop
        chain_task = asyncio.create_task(self.update_option_chain_loop())
        self.bg_tasks.append(chain_task)
        
        # Notify Node.js (only in live mode)
        if self._memory_db is None and not self.access_token.startswith("REPLAY"):
            await redis_manager.publish("trading:events", {
                "type": "STATUS",
                "user_id": self.user_id,
                "data": {"status": "RUNNING", "msg": "Trading started successfully"}
            })

    async def stop(self):
        """Stop trading for this user"""
        if not self.is_active:
            return
            
        print(f"[STOP] Stopping trading for user {self.user_id}")
        self.is_active = False
        await self.audit_log.log("TRADING_SESSION_STOP")
        
        # Gracefully stop Market Data Recorder
        if hasattr(self, 'recorder') and self.recorder:
            self.recorder.stop()
        
        # Open-Trade Audit at Shutdown
        if self.active_trade:
            self.logger.critical(
                f"[AUDIT] 🚨 CRITICAL WARNING: Active trade {self.active_trade.trade.id} "
                f"({self.active_trade.trade.symbol}) remains in status {self.active_trade.trade.status} "
                f"at session shutdown!"
            )
        try:
            db = await self._get_database()
            today_start = datetime.combine(self.clock.now().date(), datetime.min.time())
            cursor = db.trades.find({
                "user_id": self.user_id,
                "created_at": {"$gte": today_start},
                "status": {"$ne": TradeStatus.CLOSED}
            })
            unclosed_trades = await cursor.to_list(length=100)
            if unclosed_trades:
                for ut in unclosed_trades:
                    if self.active_trade and ut.get('id') == self.active_trade.trade.id:
                        continue
                    self.logger.critical(
                        f"[AUDIT] 🚨 CRITICAL WARNING: Trade {ut.get('id')} ({ut.get('symbol')}) "
                        f"remains in status {ut.get('status')} at session shutdown audit!"
                    )
        except Exception as audit_ex:
            self.logger.error(f"Failed to perform shutdown open-trade DB audit: {audit_ex}")
        
        # Stop Web Socket
        if self.ws_client:
            self.ws_client.stop()
            
        # Cancel tasks
        for task in self.bg_tasks:
            task.cancel()
        self.bg_tasks = []
        
        if self._memory_db is None and not self.access_token.startswith("REPLAY"):
            await redis_manager.publish("trading:events", {
                "type": "STATUS",
                "user_id": self.user_id,
                "data": {"status": "STOPPED", "msg": "Trading stopped"}
            })

class TradingManager:
    def __init__(self):
        self.active_traders = {} # user_id -> UserTrader

    async def handle_command(self, command: dict):
        """Handle command from Redis"""
        action = command.get("action")
        user_id = command.get("user_id")
        data = command.get("data", {})

        print(f"[CMD] Received command: {action} for {user_id}")

        if action == "START_TRADING":
            await self.start_user_trading(user_id, data)
        elif action == "STOP_TRADING":
            await self.stop_user_trading(user_id)
        elif action == "UPDATE_SETTINGS":
            await self.update_settings(user_id, data)
        else:
            print(f"[WARN] Unknown command: {action}")

    async def start_user_trading(self, user_id: str, data: dict):
        access_token = data.get("access_token")
        config = data.get("strategy_config")
        print("config:", config)    
        if not access_token:
            print(f"[ERROR] Missing access token for {user_id}")
            return

        if user_id in self.active_traders:
            print(f"[WARN] User {user_id} already active")
            return

        trader = UserTrader(user_id, access_token, config)
        print("trader:", trader)
        self.active_traders[user_id] = trader
        await trader.start()

    async def stop_user_trading(self, user_id: str):
        if user_id in self.active_traders:
            await self.active_traders[user_id].stop()
            del self.active_traders[user_id]
        else:
            print(f"[WARN] User {user_id} not found")

    async def update_settings(self, user_id: str, config: dict):
        if user_id in self.active_traders:
            self.active_traders[user_id].config = config
            print(f"[OK] Updated settings for {user_id}")
        else:
            print(f"[WARN] User {user_id} not active, cannot update settings")

# Global instance
trading_manager = TradingManager()
