from copy import deepcopy
from bson import ObjectId
from app.services.persistence_safety import write_trade, recoverable_trade, unclosed_logical_trades
from app.services.exit_quotes import resolve_exit_quote
import asyncio
import math
import os
import json
import tempfile
import threading
import hashlib
import uuid
import pandas as pd
from app.services.websocket_client import UpstoxWebSocket
from app.analyzer.config import Config
from app.services.trend_analyzer import TrendAnalyzer
from app.services.market_data_service import MarketDataService
from app.database import get_database
from app.services.redis_manager import redis_manager
from app.services.risk_engine import RiskEngine
from datetime import datetime, date, timedelta, time, timezone
from app.utils.timezone import to_ist

from typing import Dict, Optional, Any, List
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
from app.analyzer.config import Config
from app.analyzer.decision_outcome import normalize_decision_outcome
from app.utils.clock import IClock, system_clock
from app.utils.memory_db import MemoryDatabaseMock
from app.services.session_manifest import SessionManifestRecorder
from app.services.session_charges import SessionCharges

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
        self.session_manifest: Optional[SessionManifestRecorder] = None
        self._runtime_session_id = uuid.uuid4().hex
        # Optional, observational sink enabled only by replay reporting.
        self.replay_report_sink = None
        self.ws_client = None
        self.market_data_service = MarketDataService(access_token)

        # Persistence isolation (In-memory DB and mock Redis during replay)
        is_replay_memory = config.get("PERSISTENCE_MODE") == "REPLAY_MEMORY" or access_token.startswith("REPLAY")
        self._memory_db = MemoryDatabaseMock() if is_replay_memory else None

        # Managers
        self.audit_log = AuditLogger(user_id, database_provider=lambda: self._get_database(), clock=self.clock)

        # Execution Service (Paper Trading by default if not specified)
        is_paper = config.get("PAPER_TRADING", True)
        self.execution_service = OrderExecutionService(access_token, paper_trading=is_paper, user_id=user_id)
        self.session_charges = SessionCharges(self.clock.now().date())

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
        self._pending_simulated_exit: Optional[dict] = None
        self._pending_simulated_partial_exits: List[dict] = []
        self._simulated_original_quantity: Dict[str, int] = {}
        self.strike_metadata: Dict[str, dict] = {} # Full metadata for selection
        self._instrument_key_map: Dict[str, dict] = {}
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
        self.last_exit_time: Optional[datetime] = None
        self.last_exit_direction: Optional[str] = None
        self.direction_flip_cooldown_minutes: float = float(
            self.config.get("direction_flip_cooldown_minutes", 2.0)
        )
        self.post_exit_cooldown_minutes: float = float(
            self.config.get("post_exit_cooldown_minutes", 2.0)
        )

        # Dynamic Lot Size
        if "Bank" in self.target_symbol:
            self.lot_size = 30
        elif "Nifty 50" in self.target_symbol:
            self.lot_size = 75
        else:
            self.lot_size = 1

        # Heartbeat & Watchdog Telemetry (Observational / Diagnostic)
        self.last_tick_time: Optional[datetime] = None
        self.last_candle_time: Optional[datetime] = None
        self.last_evaluation_time: Optional[datetime] = None
        # The provider repeats identical I1 data on many tick frames, but
        # same-minute revisions must still reach the shared analyzer.
        self._last_evaluated_candle: Dict[str, tuple] = {}
        self.ticks_count: int = 0
        self.candles_count: int = 0
        self.evaluations_count: int = 0
        self.watchdog_interval_sec: int = int(self.config.get("WATCHDOG_INTERVAL_SEC", 60))
        self.tick_gap_threshold_sec: float = float(self.config.get("TICK_GAP_THRESHOLD_SEC", 120.0))
        self.eval_gap_threshold_sec: float = float(self.config.get("EVAL_GAP_THRESHOLD_SEC", 180.0))

        # Logging Setup
        self.logger = CustomLogger("Trader", debug_enabled=self.config.get("DEBUG_MODE", False))
        self.analyzer.logger.set_debug(self.config.get("DEBUG_MODE", False))

        # Outbox Retry Queue & Disk Journal for Crash/Restart Durability
        self._pending_trade_persistence: Dict[str, dict] = {}
        self._journal_file: str = os.path.join(os.getcwd(), "scratch", f"outbox_{self.user_id}.json")
        self._persistence_event = asyncio.Event()
        self._persistence_lock = asyncio.Lock()
        self._pending_signals = {}
        self._signal_journal = self._journal_file + ".signals"
        self._signal_journal_lock = asyncio.Lock()
        if os.path.exists(self._signal_journal):
            try:
                with open(self._signal_journal, encoding="utf-8") as stream:
                    restored_signals = json.load(stream)
                if not isinstance(restored_signals, dict):
                    raise ValueError("signal retry journal must be a JSON object")
                self._pending_signals = restored_signals
            except Exception as exc:
                # Keep the corrupt file for investigation and allow the service
                # to start; new signal writes will replace it atomically.
                self.logger.error(f"[JOURNAL] Signal retry journal could not be read: {type(exc).__name__}")
        self._load_outbox_from_journal()

        # Async Sidecar Market Data Recorder (DuckDB Parquet / Redis Stream or Legacy JSONL)
        if self.config.get("USE_DUCKDB_PARQUET_RECORDER", True):
            recorder_config = dict(self.config)
            if not is_replay_memory:
                recorder_config.setdefault("RECORDER_FINALIZE_AT", "17:05")
            self.recorder = DuckDBParquetRecorder(recorder_config, self.user_id)
        else:
            self.recorder = AsyncMarketDataRecorder(self.config, self.user_id)

        self.logger.info(f"Initialized Trader for {user_id} with Target Symbol: {self.target_symbol}")

    def _effective_session_config(self) -> dict:
        """Return the actual trader/analyzer settings and strategy constants in use."""
        strategy_constants = {
            key: value for key, value in vars(Config).items()
            if key.isupper() and not key.startswith("__")
        }
        return {
            "trader_config": deepcopy(self.config),
            "analyzer_config": deepcopy(self.analyzer.config),
            "strategy_constants": strategy_constants,
            "execution_mode": "PAPER" if self.config.get("PAPER_TRADING", True) else "LIVE",
        }

    def _emit_replay_report_event(self, event: dict) -> None:
        manifest = getattr(self, "session_manifest", None)
        if manifest is not None and event.get("signal_id"):
            try:
                manifest.record_execution_outcome(event)
            except Exception as exc:
                self.logger.warning(f"[SESSION_MANIFEST] Outcome capture failed: {type(exc).__name__}")
        sink = self.replay_report_sink
        if sink is None:
            return
        try:
            sink(dict(event))
        except Exception as exc:
            self.logger.warning(f"[REPLAY_REPORT] Event sink failed: {type(exc).__name__}")

    def _session_identity(self) -> dict:
        """Stable audit identity shared by signals, orders, and trades."""
        return {
            "session_id": getattr(self.session_manifest, "session_id", None) or self._runtime_session_id,
            "strategy_version": Config.STRATEGY_VERSION,
        }

    def _evaluation_audit(self, instrument: str, candle: dict) -> Optional[dict]:
        """Only copy evidence computed for this candle, never a previous decision."""
        state = self.analyzer._get_state(instrument)
        evaluation = getattr(state, "last_evaluation", None)
        if not isinstance(evaluation, dict):
            return None
        if evaluation.get("timestamp") != str(candle.get("timestamp")):
            return None
        return deepcopy(evaluation)

    def _opportunity_id(self, instrument: str, signal: dict, candle: dict) -> str:
        """Group intraminute re-evaluations without changing entry behaviour."""
        timestamp = candle.get("timestamp") or signal.get("timestamp")
        if hasattr(timestamp, "isoformat"):
            timestamp = timestamp.replace(second=0, microsecond=0).isoformat()
        raw = "|".join(str(value) for value in (
            instrument, timestamp, signal.get("signal"), signal.get("setup"),
        ))
        return "opp-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    def _save_outbox_to_journal(self):
        """Persist in-memory outbox retry state to disk journal for crash/restart durability."""
        try:
            os.makedirs(os.path.dirname(self._journal_file), exist_ok=True)
            with open(self._journal_file + ".tmp", "w", encoding="utf-8") as f:
                json.dump(
                    self._pending_trade_persistence,
                    f,
                    default=lambda o: o.isoformat() if isinstance(o, (datetime, date)) else (o.value if hasattr(o, "value") else str(o))
                )
            os.replace(self._journal_file + ".tmp", self._journal_file)
        except Exception as e:
            self.logger.warning(f"[JOURNAL] Failed to save outbox journal to disk: {e}")

    def _load_outbox_from_journal(self):
        """Restore pending outbox retry state from disk journal upon process startup."""
        if os.path.exists(self._journal_file):
            try:
                with open(self._journal_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict) and data:
                        self._pending_trade_persistence.update(data)
                        self.logger.mandatory(
                            f"[JOURNAL] Restored {len(self._pending_trade_persistence)} pending trade(s) "
                            f"from restart journal ({self._journal_file})."
                        )
            except Exception as e:
                self.logger.warning(f"[JOURNAL] Failed to read outbox journal: {e}")

    async def _get_database(self):
        """Return isolated in-memory DB in replay mode, or live MongoDB database."""
        if self._memory_db is not None:
            return self._memory_db
        return await get_database()

    async def sync_simulated_order_fills(self) -> None:
        """Apply deterministic replay fills to the same trade object used by live logic."""
        if getattr(self.execution_service, "is_fill_simulator", False) is not True:
            return
        context = self.active_trade
        if context is None:
            return

        pending_partials = []
        for pending in self._pending_simulated_partial_exits:
            history = await self.execution_service.get_order_history(pending["order_id"])
            order = history.get("data", {}) if isinstance(history, dict) else {}
            status = order.get("status")
            if status in {"FILLED", "PARTIALLY_FILLED"} and int(order.get("filled_qty", 0) or 0) > 0:
                await self._apply_simulated_partial_fill(order)
            elif status not in {"REJECTED", "CANCELLED"}:
                pending_partials.append(pending)
        self._pending_simulated_partial_exits = pending_partials

        if self._pending_simulated_exit is not None:
            pending = self._pending_simulated_exit
            history = await self.execution_service.get_order_history(pending["order_id"])
            order = history.get("data", {}) if isinstance(history, dict) else {}
            status = order.get("status")
            if status in {"FILLED", "PARTIALLY_FILLED"} and int(order.get("filled_qty", 0) or 0) > 0:
                self._pending_simulated_exit = None
                await self._complete_simulated_exit(order, pending["reason"])
                return
            if status in {"REJECTED", "CANCELLED"}:
                self.logger.warning(
                    f"[SIM_FILL] Exit order {pending['order_id']} {status}; position remains open"
                )
                context.trade.exit.order_id = None
                self._pending_simulated_exit = None
                await self._persist_trade_update(
                    context.trade.id, {"exit.order_id": None, "updated_at": self.clock.now()}
                )

        context = self.active_trade
        if context is None or context.trade.status != TradeStatus.SUBMITTED:
            return
        history = await self.execution_service.get_order_history(context.entry_order_id)
        order = history.get("data", {}) if isinstance(history, dict) else {}
        status = order.get("status")
        filled_qty = int(order.get("filled_qty", 0) or 0)
        if status in {"FILLED", "PARTIALLY_FILLED"} and filled_qty > 0:
            context.trade.quantity = filled_qty
            context.trade.entry.price = float(order.get("avg_price") or 0.0)
            context.trade.entry.time = datetime.fromisoformat(order["filled_at"]) if order.get("filled_at") else self.clock.now()
            context.trade.pnl.brokerage_est = float((order.get("fees") or {}).get("total_fees", 0.0))
            context.trade.status = TradeStatus.OPEN
            context.trade.updated_at = self.clock.now()
            context.entry_price = context.trade.entry.price
            await self._persist_trade_update(context.trade.id, context.trade.model_dump())
            self.logger.info(
                f"[SIM_FILL] Entry filled {filled_qty} @ {context.trade.entry.price:.2f} "
                f"(latency={order.get('latency_ms', 0)}ms)"
            )
            self._emit_replay_report_event({
                "event": "ENTRY_FILLED", "signal_id": context.trade.entry.signal_id,
                "trade_id": context.trade.id, "order_id": context.entry_order_id,
                "contract_key": context.trade.symbol, "quantity": filled_qty,
                "fill_price": context.trade.entry.price, "latency_ms": order.get("latency_ms", 0),
                "fees": (order.get("fees") or {}).get("total_fees", 0.0), "timestamp": self.clock.now(),
            })
        elif status in {"REJECTED", "CANCELLED"}:
            context.trade.status = TradeStatus.REJECTED if status == "REJECTED" else TradeStatus.CANCELLED
            context.trade.updated_at = self.clock.now()
            await self._persist_trade_update(context.trade.id, context.trade.model_dump())
            self._emit_replay_report_event({
                "event": "REJECTED_BY_EXECUTION", "gate": "EXECUTION",
                "signal_id": context.trade.entry.signal_id, "trade_id": context.trade.id,
                "order_id": context.entry_order_id, "reason": f"simulated entry {status.lower()}",
                "timestamp": self.clock.now(),
            })
            self.active_trade = None

    async def _apply_simulated_partial_fill(self, order: dict) -> None:
        context = self.active_trade
        if context is None:
            return
        filled_qty = min(int(order.get("filled_qty", 0) or 0), context.trade.quantity)
        if filled_qty <= 0:
            return
        entry_price = float(context.trade.entry.price or 0.0)
        partial_price = float(order.get("avg_price") or 0.0)
        if partial_price <= 0:
            return
        trade = context.trade
        trade.pnl.absolute = float(trade.pnl.absolute or 0.0) + (partial_price - entry_price) * filled_qty
        trade.pnl.brokerage_est = float(trade.pnl.brokerage_est or 0.0) + float(
            (order.get("fees") or {}).get("total_fees", 0.0)
        )
        trade.pnl.net_pnl = trade.pnl.absolute - trade.pnl.brokerage_est
        trade.quantity -= filled_qty
        trade.updated_at = self.clock.now()
        original_quantity = self._simulated_original_quantity.get(trade.id, trade.quantity + filled_qty)
        entry_turnover = entry_price * original_quantity
        trade.pnl.percentage = (trade.pnl.net_pnl / entry_turnover * 100.0) if entry_turnover > 0 else None
        await self._persist_trade_update(trade.id, trade.model_dump())

    async def _complete_simulated_exit(self, order: dict, reason: str) -> None:
        context = self.active_trade
        if context is None:
            return
        filled_qty = int(order.get("filled_qty", 0) or 0)
        exit_price = float(order.get("avg_price") or 0.0)
        if filled_qty <= 0 or exit_price <= 0:
            return

        entry_price = float(context.trade.entry.price or 0.0)
        gross_pnl = float(context.trade.pnl.absolute or 0.0) + (exit_price - entry_price) * filled_qty
        exit_fees = float((order.get("fees") or {}).get("total_fees", 0.0))
        total_fees = float(context.trade.pnl.brokerage_est or 0.0) + exit_fees
        net_pnl = gross_pnl - total_fees
        now = self.clock.now()
        filled_at = order.get("filled_at")
        exit_time = datetime.fromisoformat(filled_at) if filled_at else now
        trade = context.trade
        trade.status = TradeStatus.CLOSED
        trade.exit.order_id = order.get("order_id")
        trade.exit.price = exit_price
        trade.exit.time = exit_time
        trade.exit.reason = reason
        trade.exit.ltp_source = "SIMULATED_DEPTH"
        trade.exit.ltp_age_seconds = 0.0
        trade.pnl.absolute = gross_pnl
        trade.pnl.brokerage_est = total_fees
        trade.pnl.net_pnl = net_pnl
        entry_turnover = entry_price * self._simulated_original_quantity.get(trade.id, filled_qty)
        trade.pnl.percentage = (net_pnl / entry_turnover * 100.0) if entry_turnover > 0 else None
        trade.updated_at = now

        self.last_exit_time = now
        self.last_exit_direction = getattr(trade.trade_type, "value", str(trade.trade_type)).split(".")[-1]

        try:
            await self.risk_engine.record_trade(net_pnl)
        except Exception as exc:
            self.risk_engine._local_stats["locked"] = True
            self.risk_engine._local_lock_until = now + timedelta(hours=24)
            self.logger.error(f"[RISK] Simulated exit accounting failed: {type(exc).__name__}; entries blocked")
            await self.audit_log.log(
                "EXIT_RISK_ACCOUNTING_FAILED", level="ERROR", details={"trade_id": trade.id}
            )

        await self._persist_trade_update(trade.id, trade.model_dump())
        self.logger.mandatory(
            f"[SIM_FILL] EXIT Trade CLOSED ({reason}) gross={gross_pnl:.2f} "
            f"fees={total_fees:.2f} net={net_pnl:.2f}"
        )
        if reason == "STOP_LOSS" or net_pnl < 0:
            self.last_sl_time = now
            if net_pnl < 0:
                self.consecutive_losses += 1
            elif net_pnl > 0:
                self.consecutive_losses = 0
        elif net_pnl > 0:
            self.consecutive_losses = 0
        self._simulated_original_quantity.pop(trade.id, None)
        self.active_trade = None

    async def _persist_trade_update(self, trade_id: str, set_payload: dict, timeout_sec: float = 0.5) -> bool:
        """
        Persist trade lifecycle state to MongoDB with strict timeout and durable disk-journaled outbox.
        Decoupled from critical path: failure retains write in journal and triggers background worker.
        """
        if trade_id not in self._pending_trade_persistence:
            self._pending_trade_persistence[trade_id] = {}
        self._pending_trade_persistence[trade_id].update(deepcopy(set_payload))
        self._save_outbox_to_journal()
        self._persistence_event.set()

        return await self._flush_trade(trade_id, timeout_sec)

    async def _flush_trade(self, trade_id, timeout_sec):
        async with self._persistence_lock:
            payload = deepcopy(self._pending_trade_persistence.get(trade_id))
            if not payload:
                return True
            try:
                db = await self._get_database()
                await asyncio.wait_for(write_trade(db.trades, trade_id, payload), timeout_sec)
                # A newer lifecycle event may have arrived during the write.
                if self._pending_trade_persistence.get(trade_id) == payload:
                    self._pending_trade_persistence.pop(trade_id, None)
                self._save_outbox_to_journal()
                return True
            except Exception as exc:
                self.logger.warning(f"[PERSISTENCE] Retaining trade {trade_id} for retry: {exc}")
                return False

    async def flush_pending_persistence(self, timeout_sec: float = 1.0) -> int:
        flushed = 0
        for trade_id in list(self._pending_trade_persistence):
            if await self._flush_trade(trade_id, timeout_sec):
                flushed += 1
        for signal_id in list(self._pending_signals):
            payload = self._pending_signals.get(signal_id)
            if payload:
                await self._persist_signal(payload, timeout_sec)
        return flushed

    async def _persistence_worker_loop(self):
        """
        Dedicated background worker that drains the disk-journaled persistence outbox.
        Completely decoupled from the market-data lock to ensure tick processing latency is 0ms.
        """
        while self.is_active:
            try:
                if self._pending_trade_persistence or self._pending_signals:
                    await self.flush_pending_persistence(timeout_sec=1.0)
                await self.audit_log.flush()

                try:
                    await asyncio.wait_for(self._persistence_event.wait(), timeout=2.0)
                    self._persistence_event.clear()
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.exception(f"[PERSISTENCE_WORKER] Error in persistence loop: {e}")
                await asyncio.sleep(2.0)

    def _queue_signal(self, signal_record):
        signal_id = str(signal_record['_id'])
        # JSON normalization makes the retry journal serializable before dispatch.
        self._pending_signals[signal_id] = json.loads(json.dumps(signal_record, default=str))
        # Disk I/O must never block the market-data callback. The serialized
        # async writer always snapshots the latest pending state.
        try:
            asyncio.create_task(self._save_signal_journal_async())
        except RuntimeError:
            # Startup/test callers without a running loop retain the item in
            # memory; the persistence worker will journal it when started.
            pass
        self._persistence_event.set()

    def _save_signal_journal(self, snapshot=None):
        journal_dir = os.path.dirname(self._signal_journal)
        os.makedirs(journal_dir, exist_ok=True)
        # A unique temporary file prevents an older/cancelled to_thread write
        # from colliding with a later journal flush on Windows.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=journal_dir,
                prefix=os.path.basename(self._signal_journal) + '.',
                suffix='.tmp', delete=False,
            ) as stream:
                temporary = stream.name
                json.dump(self._pending_signals if snapshot is None else snapshot, stream)
                stream.flush()
                os.fsync(stream.fileno())
            for attempt in range(3):
                try:
                    os.replace(temporary, self._signal_journal)
                    temporary = None
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    threading.Event().wait(0.01 * (attempt + 1))
        finally:
            if temporary and os.path.exists(temporary):
                try:
                    os.remove(temporary)
                except OSError:
                    pass

    async def _save_signal_journal_async(self):
        lock = getattr(self, "_signal_journal_lock", None)
        if lock is None:
            lock = self._signal_journal_lock = asyncio.Lock()
        async with lock:
            snapshot = deepcopy(self._pending_signals)
            try:
                await asyncio.to_thread(self._save_signal_journal, snapshot)
                return True
            except OSError as exc:
                # Pending records remain in memory for the persistence worker.
                # Consume the exception here because callers from _queue_signal
                # are deliberately fire-and-forget tasks.
                self.logger.warning(
                    f"[JOURNAL] Signal journal flush deferred: {type(exc).__name__}"
                )
                return False

    async def _persist_signal(self, signal_record: dict, timeout_sec: float = 0.5) -> Optional[str]:
        signal_id = str(signal_record['_id'])
        payload = deepcopy(signal_record)
        payload['_id'] = ObjectId(signal_id)
        # Strip the dispatch-only reference, including older queued payloads.
        # The stable identity is the top-level Mongo ``_id``/record ``signal_id``;
        # keep legacy signal_data shape compatible while session/opportunity
        # metadata remains available at the record level.
        payload.get('signal_data', {}).pop('signal_id', None)
        for container in (payload, payload.get('candle', {}), payload.get('signal_data', {})):
            if isinstance(container.get('timestamp'), str):
                container['timestamp'] = datetime.fromisoformat(container['timestamp'])
        try:
            db = await self._get_database()
            await asyncio.wait_for(db.signals.update_one(
                {'_id': payload['_id']}, {'$set': payload}, upsert=True), timeout_sec)
            self._pending_signals.pop(signal_id, None)
            await self._save_signal_journal_async()
            return signal_id
        except Exception as exc:
            # This runs outside the market-data callback task. Ensure the
            # failed write is durable before returning to the retry worker.
            await self._save_signal_journal_async()
            self.logger.warning(f"[PERSISTENCE] Signal {signal_id} retained for retry: {exc}")
            return None

    async def _persist_snapshot(self, snapshot: dict, timeout_sec: float = 0.5) -> bool:
        """Persist option chain snapshot to DB with strict timeout."""
        try:
            db = await self._get_database()
            await asyncio.wait_for(
                db.snapshots.insert_one(snapshot),
                timeout=timeout_sec
            )
            return True
        except Exception as db_ex:
            self.logger.warning(f"[PERSISTENCE] Market snapshot persistence failed: {db_ex}")
            return False

    async def _audit_market_close(self, candle_timestamp):
        now = to_ist(self.clock.now())
        audit_hour, audit_minute = map(int, EOD_AUDIT_AT.split(":"))
        if (to_ist(candle_timestamp).date() != now.date()
                or now.time() < time(audit_hour, audit_minute)
                or getattr(self, 'eod_audit_date', None) == now.date()):
            return
        db = await self._get_database()
        unclosed = await unclosed_logical_trades(db.trades, self.user_id, now.date())
        self.logger.info("Executing End-of-Day Open-Trade Audit...")
        if self.active_trade:
            self.logger.critical(
                f"[AUDIT] Active trade {self.active_trade.trade.id} "
                f"({self.active_trade.trade.symbol}) remains in status {self.active_trade.trade.status} "
                f"at market close ({EOD_AUDIT_AT} IST)!")
        for trade in unclosed:
            if self.active_trade and trade.get('id') == self.active_trade.trade.id:
                continue
            self.logger.critical(
                f"[AUDIT] Trade {trade.get('id')} ({trade.get('symbol')}) "
                f"remains in status {trade.get('status')} at market close ({EOD_AUDIT_AT} IST)!")
        # A failed DB query must remain eligible for retry on the next tick.
        self.eod_audit_date = now.date()

    def _refresh_stream_quotes(self, message):
        # Runs without awaiting, before the lifecycle lock. Incoming quotes can
        # refresh while an earlier callback waits for an order/REST response.
        now = self.clock.now()
        for key, feed in message.get('feeds', {}).items():
            key = key.replace(':', '|')
            if 'INDEX' in key:
                continue
            ff = feed.get('ff', feed.get('fullFeed', {}))
            market = ff.get('marketFF', {})
            oc = feed.get('oc', feed.get('optionChain', {}))
            ltpc = feed.get('ltpc') or market.get('ltpc') or oc.get('ltpc') or {}
            value = ltpc.get('ltp')
            if not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
                continue
            meta = next((m for m in self.strike_metadata.values()
                         if m.get('instrument_key', '').replace(':', '|') == key), None)
            if meta is not None:
                meta['ltp'] = value
                meta['last_update_time'] = now

    async def on_market_data(self, message):
        """Callback from WebSocket"""
        if not self.access_token.startswith("REPLAY"):
            self._refresh_stream_quotes(message)
        async with self._market_data_lock:
            await self._on_market_data_internal(message, quotes_refreshed=not self.access_token.startswith("REPLAY"))

    async def _on_market_data_internal(self, message, quotes_refreshed=False):
        """Internal callback to handle market data sequentially"""
        try:
            # Advance simulation clock strictly per tick from recv_ts (if available)
            recv_ts = message.get("recv_ts")
            if recv_ts and hasattr(self.clock, "set_from_recv_ts"):
                self.clock.set_from_recv_ts(recv_ts)

            now_ts = self.clock.now()
            self.last_tick_time = now_ts
            self.ticks_count += 1

            feeds = message.get("feeds", {})
            for instrument_key, feed in feeds.items():

                # Check if it's an Index or Option
                # Normalize key to PIPE format for consistency with Analyzer/Warmup
                instrument_key = instrument_key.replace(':', '|')
                is_index = "INDEX" in instrument_key
                if self.session_manifest is not None:
                    try:
                        self.session_manifest.record_market_diagnostic(
                            now_ts, instrument_key, feed, message.get('currentTs'))
                    except Exception as diagnostic_ex:
                        self.logger.error(
                            f"[SESSION_MANIFEST] Diagnostic capture failed: {type(diagnostic_ex).__name__}")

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
                elif not is_index:
                    # Update option price cache if it's in our strike metadata (O(1) lookup)
                    # This ensures PnL is calculated on live data, not stale 5-min snapshots
                    meta = self.strike_metadata.get(instrument_key)
                    if not meta:
                        # Fallback check by instrument_key value if keyed by label
                        meta = getattr(self, "_instrument_key_map", {}).get(instrument_key)
                    if not meta:
                        # Normal option-chain metadata is keyed by strike label.
                        # Also support metadata injected by recovery/replay callers.
                        meta = next((item for item in self.strike_metadata.values()
                                     if item.get('instrument_key', '').replace(':', '|') == instrument_key), None)
                        if meta:
                            self._instrument_key_map[instrument_key] = meta

                    if meta:
                        streamed_greeks = dict(inner_ff.get('optionGreeks') or oc.get('optionGreeks') or {})
                        # Preserve provider IV units explicitly; do not mix stream and chain IV.
                        if inner_ff.get('iv') is not None:
                            streamed_greeks['iv'] = inner_ff['iv']
                            meta['iv_unit'] = 'fraction'
                        elif oc.get('iv') is not None:
                            streamed_greeks['iv'] = oc['iv']
                            meta['iv_unit'] = 'fraction'
                        for field in ('delta', 'theta', 'gamma', 'vega', 'iv', 'rho'):
                            if streamed_greeks.get(field) is not None:
                                meta[field] = streamed_greeks[field]
                                meta.setdefault('greeks_updated_at', {})[field] = to_ist(now_ts).isoformat()
                                meta.setdefault('greeks_source', {})[field] = 'STREAM'

                    if meta and ltp and ltp > 0:
                        if not quotes_refreshed:
                            meta['ltp'] = ltp
                            meta['last_update_time'] = now_ts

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
                                      'volume': float(c.get('volume', c.get('vol', 0)) or 0)
                                  }
                                  self.last_candle_time = now_ts
                                  self.candles_count += 1
                                  if c.get('interval') == 'I1': break # Prefer 1min

                # Startup snapshots may contain the previous session's closing candle.
                # They must not drive today's entries, exits, or EOD audit.
                if candle and to_ist(candle['timestamp']).date() != to_ist(now_ts).date():
                    self.logger.debug(f"Skipping out-of-session candle for {instrument_key}: {candle['timestamp']}")
                    continue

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
                if (
                    self.active_trade
                    and (
                        getattr(self.execution_service, "is_fill_simulator", False) is not True
                        or self.active_trade.trade.status in {TradeStatus.OPEN, TradeStatus.PARTIALLY_FILLED}
                    )
                    and self._pending_simulated_exit is None
                    and not self._pending_simulated_partial_exits
                    and candle
                    and instrument_key == self.target_symbol
                ):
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
                        now_ts = self.clock.now()

                        if "update_sl" in actions:
                            new_sl = float(actions["update_sl"])
                            self.active_trade.trade.risk_params.trailing_sl = new_sl
                            self.active_trade.trade.updated_at = now_ts
                            await self._persist_trade_update(
                                self.active_trade.trade.id,
                                {
                                    "risk_params.trailing_sl": new_sl,
                                    "updated_at": now_ts
                                }
                            )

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

                                if getattr(self.execution_service, "is_fill_simulator", False) is True:
                                    simulated_fill = exit_resp.get("fill")
                                    if simulated_fill is not None:
                                        await self._apply_simulated_partial_fill({
                                            "order_id": simulated_fill.order_id,
                                            "filled_qty": simulated_fill.filled_qty,
                                            "avg_price": simulated_fill.avg_fill_price,
                                            "fees": simulated_fill.fees.to_dict(),
                                        })
                                    elif exit_resp.get("data", {}).get("order_id"):
                                        self._pending_simulated_partial_exits.append({
                                            "order_id": exit_resp["data"]["order_id"]
                                        })
                                    self.logger.info(
                                        f"[SIM_FILL] Partial exit submitted for {partial_qty}; "
                                        "position quantity will change after fill."
                                    )
                                    continue

                                if exit_resp.get("status") != "success":
                                    continue
                                if self.config.get("PAPER_TRADING", True):
                                    partial_price, _, _ = await resolve_exit_quote(
                                        self.market_data_service, self.active_trade.trade.symbol,
                                        self.strike_metadata, self.clock,
                                        replay=self.access_token.startswith("REPLAY"), logger=self.logger)
                                    pnl = self.active_trade.trade.pnl
                                    if partial_price is None:
                                        pnl.absolute = None
                                        pnl.net_pnl = None
                                        self.risk_engine._unpriced_blocked = True
                                        try:
                                            await asyncio.wait_for(self.risk_engine.block_unpriced_entries("Unpriced paper partial exit"), timeout=2.0)
                                        except Exception as exc:
                                            self.logger.error(f"[RISK] Partial exit block persistence failed: {type(exc).__name__}")
                                    elif pnl.absolute is not None:
                                        pnl.absolute += (partial_price - self.active_trade.entry_price) * partial_qty
                                        pnl.brokerage_est += self._estimate_paper_fees(self.active_trade.trade, "SELL", partial_price, partial_qty)
                                        pnl.net_pnl = pnl.absolute - pnl.brokerage_est
                                # Reduce active quantity
                                self.active_trade.trade.quantity -= partial_qty
                                self.active_trade.trade.updated_at = now_ts
                                await self._persist_trade_update(
                                    self.active_trade.trade.id,
                                    {
                                        "quantity": self.active_trade.trade.quantity,
                                        "pnl": self.active_trade.trade.pnl.model_dump(),
                                        "updated_at": now_ts
                                    }
                                )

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

                            # Verify Broker Order Execution Confirmation
                            is_confirmed = (
                                isinstance(exit_resp, dict) and
                                (exit_resp.get("status") == "success" or exit_resp.get("data", {}).get("order_id"))
                            )
                            if not is_confirmed:
                                self.logger.error(f"[EXIT] ❌ Broker exit order rejected/failed: {exit_resp}")
                                return

                            if getattr(self.execution_service, "is_fill_simulator", False) is True:
                                simulated_fill = exit_resp.get("fill")
                                if simulated_fill is None:
                                    self._pending_simulated_exit = {
                                        "order_id": exit_resp.get("data", {}).get("order_id"),
                                        "reason": reason,
                                    }
                                    self.active_trade.trade.exit.order_id = self._pending_simulated_exit["order_id"]
                                    self.active_trade.trade.exit.reason = reason
                                    self.active_trade.trade.updated_at = self.clock.now()
                                    await self._persist_trade_update(
                                        self.active_trade.trade.id,
                                        {
                                            "exit.order_id": self._pending_simulated_exit["order_id"],
                                            "exit.reason": reason,
                                            "updated_at": self.clock.now(),
                                        },
                                    )
                                    return

                                await self._complete_simulated_exit({
                                    "order_id": simulated_fill.order_id,
                                    "filled_qty": simulated_fill.filled_qty,
                                    "avg_price": simulated_fill.avg_fill_price,
                                    "filled_at": simulated_fill.filled_at,
                                    "fees": simulated_fill.fees.to_dict(),
                                    "latency_ms": simulated_fill.latency_ms,
                                }, reason)
                                return

                            exit_option_price, ltp_source, ltp_age_seconds = await resolve_exit_quote(
                                self.market_data_service, self.active_trade.trade.symbol,
                                self.strike_metadata, self.clock,
                                replay=self.access_token.startswith("REPLAY"), logger=self.logger)
                            entry = self.active_trade.entry_price
                            accumulated_pnl = self.active_trade.trade.pnl.absolute
                            pnl_amt = (accumulated_pnl + (exit_option_price - entry) * self.active_trade.trade.quantity
                                       if exit_option_price is not None and accumulated_pnl is not None else None)
                            try:
                                if pnl_amt is None:
                                    await self.risk_engine.record_unpriced_trade()
                                else:
                                    # Ordinary paper fees are added below before
                                    # the final net P&L is recorded for risk.
                                    pass
                            except Exception as exc:
                                self.risk_engine._local_stats['locked'] = True
                                self.risk_engine._local_lock_until = self.clock.now() + timedelta(hours=24)
                                if pnl_amt is None:
                                    self.risk_engine._unpriced_blocked = True
                                self.logger.error(f"[RISK] Exit accounting failed: {type(exc).__name__}; entries blocked")
                                await self.audit_log.log('EXIT_RISK_ACCOUNTING_FAILED', level='ERROR',
                                                         details={'trade_id': self.active_trade.trade.id})

                            # Update Persistence
                            now_ts = self.clock.now()
                            self.active_trade.trade.status = TradeStatus.CLOSED
                            self.active_trade.trade.exit.time = now_ts
                            self.active_trade.trade.updated_at = now_ts
                            self.active_trade.trade.exit.price = exit_option_price
                            self.active_trade.trade.exit.order_id = exit_resp.get("data", {}).get("order_id")
                            self.active_trade.trade.exit.reason = reason
                            self.active_trade.trade.exit.ltp_source = ltp_source
                            self.active_trade.trade.exit.ltp_age_seconds = ltp_age_seconds
                            self.active_trade.trade.pnl.absolute = pnl_amt
                            if pnl_amt is not None and self.config.get("PAPER_TRADING", True):
                                fees = self._estimate_paper_fees(self.active_trade.trade, "SELL", exit_option_price, self.active_trade.trade.quantity)
                                self.active_trade.trade.pnl.brokerage_est += fees
                                self.active_trade.trade.pnl.net_pnl = pnl_amt - self.active_trade.trade.pnl.brokerage_est
                            if pnl_amt is None:
                                self.active_trade.trade.pnl.net_pnl = None
                                self.active_trade.trade.pnl.percentage = None
                            if pnl_amt is not None:
                                try:
                                    await self.risk_engine.record_trade(
                                        self.active_trade.trade.pnl.net_pnl
                                        if self.active_trade.trade.pnl.net_pnl is not None else pnl_amt
                                    )
                                except Exception as exc:
                                    self.risk_engine._local_stats['locked'] = True
                                    self.risk_engine._local_lock_until = self.clock.now() + timedelta(hours=24)
                                    self.logger.error(f"[RISK] Net exit accounting failed: {type(exc).__name__}; entries blocked")

                            trade_id = self.active_trade.trade.id
                            closed_payload = self.active_trade.trade.model_dump()
                            if self.active_trade.trade.fill_source is None:
                                closed_payload.pop("fill_source", None)
                            await self._persist_trade_update(trade_id, closed_payload)
                            if pnl_amt is None:
                                await self.audit_log.log('EXIT_PRICE_UNAVAILABLE', level='ERROR', details={
                                    'trade_id': trade_id, 'order_id': self.active_trade.trade.exit.order_id,
                                    'symbol': self.active_trade.trade.symbol, 'reason': reason,
                                    'action': 'New entries locked pending verified exit-price reconciliation'})

                            self.logger.mandatory(f"EXIT Trade CLOSED ({reason}) PnL: {pnl_amt} | OrderID: {self.active_trade.trade.exit.order_id}")

                            self.last_exit_time = now_ts
                            trade_type = self.active_trade.trade.trade_type
                            self.last_exit_direction = getattr(trade_type, "value", str(trade_type)).split(".")[-1]

                            # Start SL cooldown timer to prevent immediate re-entry
                            if reason == "STOP_LOSS" or (pnl_amt is not None and pnl_amt < 0):
                                self.last_sl_time = self.clock.now()
                                if pnl_amt is not None and pnl_amt < 0:
                                    self.consecutive_losses += 1
                                elif pnl_amt is not None and pnl_amt > 0:
                                    self.consecutive_losses = 0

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
                            elif pnl_amt is not None and pnl_amt > 0:
                                # Winning trade — reset the consecutive loss counter
                                self.consecutive_losses = 0

                            self.active_trade = None

                if candle and instrument_key == self.target_symbol:
                    await self._audit_market_close(candle['timestamp'])

                # 2. Analyze for New Signals
                if is_index:
                    if candle:
                        # A provider candle can change within the same minute.
                        # Skip identical repeats, preserving all OHLCV revisions.
                        candle_version = tuple(candle.get(key) for key in
                                               ("timestamp", "open", "high", "low", "close", "volume"))
                        if self._last_evaluated_candle.get(instrument_key) == candle_version:
                            continue
                        self.logger.debug(f"🔍 Analyzing {instrument_key} for signals (T={candle['timestamp'].strftime('%H:%M:%S')})...")
                        start_time = datetime.now()
                        # Offload heavy pandas/TA calculations to a separate thread to unblock the asyncio event loop
                        signal = await asyncio.to_thread(self.analyzer.process_tick, instrument_key, candle, True)
                        self._last_evaluated_candle[instrument_key] = candle_version
                        latency_ms = (datetime.now() - start_time).total_seconds() * 1000
                        self.last_evaluation_time = self.clock.now()
                        self.evaluations_count += 1
                        evaluation_audit = self._evaluation_audit(instrument_key, candle)
                        if not signal and evaluation_audit is not None:
                            # Persist completed neutral/filter decisions without dispatching them.
                            audit_id = ObjectId()
                            audit_identity = self._session_identity()
                            audit_signal = {
                                "signal": "NEUTRAL",
                                "decision": evaluation_audit["decision"],
                                "rejection_reason": evaluation_audit.get("rejection_reason"),
                                "setup": evaluation_audit.get("setup_detected"),
                            }
                            audit_record = {
                                "_id": audit_id, "signal_id": str(audit_id), "user_id": self.user_id,
                                "timestamp": self.clock.now(), "instrument": instrument_key,
                                "candle": deepcopy(candle), "signal_data": audit_signal,
                                "analysis": evaluation_audit, **audit_identity,
                                "opportunity_id": self._opportunity_id(instrument_key, audit_signal, candle),
                            }
                            self._queue_signal(audit_record)
                            asyncio.create_task(self._persist_signal(audit_record, timeout_sec=0.5))

                        if signal:
                            # Allocate identity before manifest recording as well as DB dispatch.
                            signal_id = ObjectId()
                            identity = self._session_identity()
                            opportunity_id = self._opportunity_id(instrument_key, signal, candle)
                            signal["signal_id"] = str(signal_id)
                            signal.update(identity, opportunity_id=opportunity_id)
                            if self.session_manifest is not None:
                                try:
                                    analyzer_state = self.analyzer._get_state(instrument_key)
                                    oi_history = list(getattr(analyzer_state, "oi_history", []) or [])
                                    latest_oi = oi_history[-1] if oi_history else {}
                                    oi_timestamp = latest_oi.get("timestamp")
                                    pcr_age_seconds = None
                                    if oi_timestamp is not None:
                                        pcr_age_seconds = (
                                            to_ist(self.clock.now()) - to_ist(oi_timestamp)
                                        ).total_seconds()
                                    self.session_manifest.record_decision(
                                        decision_at=self.clock.now(),
                                        candle=candle,
                                        signal_data=signal,
                                        effective_config=self._effective_session_config(),
                                        pcr_context={
                                            "latest_oi": latest_oi,
                                            "oi_history_count": len(oi_history),
                                            "pcr_age_seconds": pcr_age_seconds,
                                            "last_indicators": getattr(analyzer_state, "last_indicators", {}),
                                        },
                                    )
                                except Exception as manifest_ex:
                                    self.logger.error(
                                        f"[SESSION_MANIFEST] Could not record decision: {type(manifest_ex).__name__}"
                                    )
                            # Allocate the reference before dispatch; retries retain the same identity.
                            persisted_signal = deepcopy(signal)
                            persisted_signal.pop("signal_id", None)
                            self._emit_replay_report_event({
                                "event": "SIGNAL_GENERATED", "signal_id": str(signal_id),
                                **identity, "opportunity_id": opportunity_id,
                                "timestamp": self.clock.now(), "candle_timestamp": candle.get("timestamp"),
                                "instrument": instrument_key, "direction": signal.get("signal"),
                                "setup": signal.get("setup"), "signal_data": deepcopy(signal),
                            })
                            signal_record = {
                                "_id": signal_id,
                                "signal_id": str(signal_id),
                                "user_id": self.user_id,
                                "timestamp": self.clock.now(),
                                "instrument": instrument_key,
                                "candle": candle,
                                "signal_data": persisted_signal,
                                "latency_ms": latency_ms,
                                "analysis": evaluation_audit,
                                **identity, "opportunity_id": opportunity_id,
                            }
                            self._queue_signal(signal_record)
                            try:
                                asyncio.create_task(self._persist_signal(signal_record, timeout_sec=0.5))
                            except RuntimeError:
                                pass

                            if signal.get("signal") in ["BUY_CALL", "BUY_PUT"] and not self.active_trade:
                                dispatch_signal = dict(signal, signal_id=str(signal_id))
                                outcome = await self.handle_signal(dispatch_signal)
                                if not isinstance(outcome, dict):
                                    if asyncio.iscoroutine(outcome):
                                        outcome.close()
                                    outcome = {"event": "ORDER_SUBMITTED", "reason": "signal handler completed without a structured result"}
                                self._emit_replay_report_event({
                                    **outcome,
                                    "signal_id": str(signal_id), "timestamp": self.clock.now(),
                                    "session_id": signal.get("session_id"),
                                    "strategy_version": signal.get("strategy_version"),
                                    "opportunity_id": signal.get("opportunity_id"),
                                    "direction": signal.get("signal"), "setup": signal.get("setup"),
                                })
                            elif signal.get("signal") in ["BUY_CALL", "BUY_PUT"]:
                                self._emit_replay_report_event({
                                    "event": "REJECTED_BY_ACTIVE_TRADE", "signal_id": str(signal_id),
                                    "session_id": signal.get("session_id"), "strategy_version": signal.get("strategy_version"),
                                    "opportunity_id": signal.get("opportunity_id"),
                                    "timestamp": self.clock.now(), "direction": signal.get("signal"),
                                    "setup": signal.get("setup"), "reason": "an active trade already exists",
                                })
                            else:
                                self._emit_replay_report_event({
                                    "event": "IGNORED", "signal_id": str(signal_id),
                                    "session_id": signal.get("session_id"), "strategy_version": signal.get("strategy_version"),
                                    "opportunity_id": signal.get("opportunity_id"),
                                    "timestamp": self.clock.now(), "direction": signal.get("signal"),
                                    "setup": signal.get("setup"),
                                    "reason": signal.get("reason") or signal.get("rejection_reason") or "non-entry analyzer result",
                                })
                    else:
                        self.logger.debug(f"Skipping {instrument_key}: No OHLC candle data in this tick.")

        except Exception as e:
            self.logger.exception("Error in on_market_data")

    async def handle_signal(self, signal: dict):
        """Callback when trend_analyzer finds a setup"""
        async with self._signal_lock:
            if self.active_trade: return {"event": "REJECTED_BY_ACTIVE_TRADE", "reason": "an active trade already exists"}

        # Avoid immediate churn after any exit. A separate, potentially longer
        # direction-flip cooldown remains available for opposite-side entries.
        # Both use the injected clock for replay parity.
        last_exit_time = getattr(self, "last_exit_time", None)
        last_exit_direction = getattr(self, "last_exit_direction", None)
        flip_cooldown = float(getattr(self, "direction_flip_cooldown_minutes", 2.0))
        incoming_direction = "CALL" if signal.get("signal") == "BUY_CALL" else (
            "PUT" if signal.get("signal") == "BUY_PUT" else None
        )
        if last_exit_time is not None and last_exit_direction and incoming_direction:
            elapsed_min = (self.clock.now() - last_exit_time).total_seconds() / 60
            post_exit_cooldown = float(getattr(self, "post_exit_cooldown_minutes", 2.0))
            if elapsed_min < post_exit_cooldown:
                remaining = max(0.0, post_exit_cooldown - elapsed_min)
                self.logger.mandatory(
                    f"Signal REJECTED (Post-Exit Cooldown {post_exit_cooldown:g}m): "
                    f"{signal['signal']} | {remaining:.1f} min remaining | Previous: {last_exit_direction}"
                )
                return {
                    "event": "REJECTED_BY_POST_EXIT_COOLDOWN",
                    "gate": "POST_EXIT_COOLDOWN",
                    "reason": f"{remaining:.1f} minutes remain after {last_exit_direction} exit",
                }
            if incoming_direction != last_exit_direction and elapsed_min < flip_cooldown:
                remaining = max(0.0, flip_cooldown - elapsed_min)
                self.logger.mandatory(
                    f"Signal REJECTED (Direction Flip Cooldown {flip_cooldown:g}m): "
                    f"{signal['signal']} | {remaining:.1f} min remaining | Previous: {last_exit_direction}"
                )
                return {
                    "event": "REJECTED_BY_DIRECTION_FLIP_COOLDOWN",
                    "gate": "DIRECTION_FLIP_COOLDOWN",
                    "reason": f"{remaining:.1f} minutes remain after {last_exit_direction} exit",
                }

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
                return {"event": "REJECTED_BY_SL_COOLDOWN", "gate": "SL_COOLDOWN", "reason": f"{remaining:.1f} minutes remain"}

            # Post-Drawdown High-Conviction Gate: Require Score >= 9 when recovering from 2+ consecutive losses
            confidence = signal.get("confidence")
            if confidence is None:
                confidence = signal.get("score", 0)
            if self.consecutive_losses >= 2 and (confidence or 0) < 9:
                self.logger.mandatory(
                    f"🚫 Signal REJECTED (Post-Drawdown High-Conviction Gate): Score={confidence} < 9 "
                    f"required after {self.consecutive_losses} consecutive losses | Setup: {signal.get('setup', '?')}"
                )
                return {"event": "REJECTED_BY_DRAWDOWN_GATE", "gate": "DRAWDOWN", "reason": f"score {confidence} below required 9"}

        # Risk Check
        can_trade, reason = await self.risk_engine.can_trade()
        if not can_trade:
             self.logger.mandatory(f"Signal REJECTED (Risk): {signal['signal']} | Reason: {reason}")
             await self.audit_log.log('SIGNAL_REJECTED', level='WARN', details={
                 'signal_id': signal.get('signal_id'), 'signal': signal['signal'],
                 'gate': 'RISK', 'reason': reason})
             return {"event": "REJECTED_BY_RISK", "gate": "RISK", "reason": reason}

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
                return {"event": "REJECTED_BY_AI", "gate": "AI", "reason": ai_reason}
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
            return {"event": "REJECTED_BY_OPTION_MAPPING", "gate": "OPTION_MAPPING", "reason": f"strike {strike_key} not found"}

        # --- Depth & Spread Gating Filter ---
        if self.config.get("ENABLE_DEPTH_GATING", False):
            meta = self.strike_metadata.get(strike_label)
            if meta:
                depth = meta.get('depth', [])
                if not depth:
                    if self.config.get("REQUIRE_DEPTH_TO_ENTER", False):
                        self.logger.mandatory(f"[BLOCKED] Signal REJECTED (Depth): No Market Depth data available for {strike_label}")
                        return {"event": "REJECTED_BY_DEPTH", "gate": "DEPTH", "reason": "required market depth unavailable", "contract_key": instrument_key_to_trade}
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
                        return {"event": "REJECTED_BY_SPREAD", "gate": "SPREAD", "reason": f"spread {spread:.2f} exceeds {max_spread:.2f}", "contract_key": instrument_key_to_trade}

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
                        return {"event": "REJECTED_BY_DEPTH", "gate": "DEPTH", "reason": f"available {cumulative_qty} below required {min_depth_qty}", "contract_key": instrument_key_to_trade}

        # --- Level-2 Dual Guard Filter (Spread < ₹3.50 + Imbalance > +0.15) ---
        if self.config.get("ENABLE_L2_DUAL_GUARD", False):
            meta = self.strike_metadata.get(strike_label)
            if meta:
                l2_passed, l2_reason = check_l2_dual_guard(meta, self.config, setup_name=signal.get('setup', 'VWAP_BOUNCE'))
                if not l2_passed:
                    self.logger.info(f"[ANALYSIS] NEUTRAL | {l2_reason} | setup={signal.get('setup')} | direction={signal.get('signal')}")
                    self.logger.mandatory(f"[BLOCKED] Signal REJECTED (L2 Dual Guard): {l2_reason} for {strike_label}")
                    return {"event": "REJECTED_BY_L2_GUARD", "gate": "L2", "reason": l2_reason, "contract_key": instrument_key_to_trade}

        if signal.get("setup") == "OPENING_RANGE_BREAKOUT":
            opening_state = self.analyzer._get_state(self.target_symbol)
            if opening_state.orb.get("entry_date") == self.clock.now().date():
                return {"event": "REJECTED_BY_OPENING_LIMIT", "reason": "opening entry already used today"}

        # 2. Place Broker Order
        base_lots = self.config.get("lots", 1)
        size_multiplier = signal.get("size_multiplier", 1.0)
        lots = base_lots * size_multiplier

        # Exchange orders must use whole lots.  A fractional risk multiplier
        # (for example 0.5 in a range regime) still has to be represented by
        # the smallest legal order, matching PositionManager's sizing path.
        raw_qty = lots * self.lot_size
        import math
        if not math.isfinite(lots) or lots <= 0:
            self.logger.mandatory(f"[BLOCKED] Requested size {lots} is invalid")
            return {"event": "REJECTED_BY_SIZING", "gate": "SIZING", "reason": "requested size invalid", "contract_key": instrument_key_to_trade}
        if lots < 1:
            return {"event": "REJECTED_BY_SIZING", "gate": "SIZING", "reason": "requested size below one legal lot", "contract_key": instrument_key_to_trade}
        full_lots = math.floor(lots)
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
        selected_meta = self.strike_metadata.get(strike_label, {})
        option_ltp = selected_meta.get('ltp', 0)
        # A paper BUY must use the executable side of the current quote when
        # depth is available. Cached LTP can lag the depth stream (the 11:26
        # session loss exposed a 28-point mismatch). Keep the LTP fallback only
        # when no valid ask is available; never invent a price.
        depth = selected_meta.get('depth') or []
        best_ask = float(depth[0].get('ap', 0) or depth[0].get('askPrice', 0) or 0) if depth else 0.0
        quote_time = selected_meta.get('last_update_time')
        quote_fresh = True
        if quote_time is not None:
            try:
                quote_fresh = (self.clock.now() - quote_time).total_seconds() <= 2.0
            except Exception:
                quote_fresh = False
        if best_ask > 0 and quote_fresh and self.config.get("PAPER_TRADING", True):
            option_ltp = best_ask
            self.logger.info(f"[ENTRY_QUOTE] Using executable ask Rs.{option_ltp:.2f} for {strike_label}")
        limit_price = 0.0
        if option_ltp > 0:
            limit_price = round(option_ltp * 1.02, 1) # 2% max slippage
            order_type = "LIMIT"
        else:
            order_type = "MARKET" # Fallback if no option LTP available

        simulated_execution = getattr(self.execution_service, "is_fill_simulator", False) is True
        if simulated_execution:
            # Replay consumes the recorded order book; a market sweep models the actual
            # displayed ask and depth at arrival, while live logic keeps its limit rule.
            order_type = "MARKET"
            limit_price = 0.0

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
            return {"event": "REJECTED_BY_EXECUTION", "gate": "EXECUTION", "reason": order_resp.get("message") or "order service error"}

        order_id = order_resp.get("data", {}).get("order_id")
        simulated_fill = order_resp.get("fill") if simulated_execution else None
        fill_price = float(getattr(simulated_fill, "avg_fill_price", 0.0) or 0.0)
        pending_simulated_fill = simulated_execution and simulated_fill is None
        simulated_fill_status = getattr(simulated_fill, "status", None)

        # New: Log actual Option Execution LTP for the parser
        self.logger.mandatory(f"EXECUTION_LTP: {instrument_key_to_trade} @ {option_ltp if option_ltp > 0 else 'MARKET'}")

        # 3. Create Virtual Trade Wrapper
        now_ts = self.clock.now()
        trade_type = TradeType.CALL if "CALL" in signal['signal'] else TradeType.PUT
        v_trade = VirtualTrade(
            user_id=self.user_id,
            session_id=signal.get("session_id"),
            strategy_version=signal.get("strategy_version", Config.STRATEGY_VERSION),
            opportunity_id=signal.get("opportunity_id"),
            symbol=instrument_key_to_trade,
            label=strike_label, # Store human readable strike (e.g. 55000_PE)
            trade_type=trade_type,
            fill_source="SIMULATED" if simulated_execution else None,
            quantity=qty,
            mode="PAPER" if self.config.get("PAPER_TRADING", True) else "LIVE",
            status=(
                TradeStatus.SUBMITTED if pending_simulated_fill
                else (TradeStatus.OPEN if not simulated_execution or simulated_fill_status in {"FILLED", "PARTIALLY_FILLED"}
                      else TradeStatus.REJECTED)
            ),
            created_at=now_ts,
            updated_at=now_ts,
            entry=TradeEntry(
                price=fill_price if simulated_fill is not None else (0.0 if pending_simulated_fill else (option_ltp if option_ltp > 0 else limit_price)),
                order_id=order_id,
                time=(datetime.fromisoformat(simulated_fill.filled_at) if simulated_fill and simulated_fill.filled_at
                      else signal.get('timestamp') or now_ts),
                signal_id=signal.get('signal_id'),
                index_price=signal['entry_price']
            ),
            risk_params=RiskParams(
                initial_sl=signal['stop_loss'],
                trailing_sl=signal['stop_loss'],
                target=signal['target']
            )
        )

        if signal.get("setup") == "OPENING_RANGE_BREAKOUT" and v_trade.status in {TradeStatus.OPEN, TradeStatus.SUBMITTED}:
            self.analyzer._get_state(self.target_symbol).orb["entry_date"] = self.clock.now().date()

        # 4. Create Context
        if v_trade.status in {TradeStatus.OPEN, TradeStatus.SUBMITTED}:
            self.active_trade = ActiveTradeContext(
                v_trade,
                atr=signal['atr'],
                sl=signal['stop_loss'],
                target=signal['target'],
                entry_order_id=order_id
            )
            if simulated_fill is not None:
                self.active_trade.trade.pnl.brokerage_est = simulated_fill.fees.total_fees
                self.active_trade.entry_price = fill_price
            if simulated_execution:
                self._simulated_original_quantity[v_trade.id] = qty
            elif self.config.get("PAPER_TRADING", True) and v_trade.entry.price and v_trade.entry.price > 0:
                v_trade.pnl.brokerage_est = self._estimate_paper_fees(v_trade, "BUY", v_trade.entry.price, qty)

        # Save Initial Trade to DB (via durable outbox persistence)
        trade_payload = v_trade.model_dump()
        if v_trade.fill_source is None:
            trade_payload.pop("fill_source", None)
        await self._persist_trade_update(v_trade.id, trade_payload)

        print(f"[OK] Trade Initialized (Order {order_id})")
        return {
            "event": "ORDER_SUBMITTED" if pending_simulated_fill else ("TRADE_OPENED" if v_trade.status == TradeStatus.OPEN else "REJECTED_BY_EXECUTION"),
            "gate": "EXECUTION", "trade_id": v_trade.id, "order_id": order_id,
            "contract_key": instrument_key_to_trade, "quantity": qty, "fill_source": v_trade.fill_source,
            "reason": "awaiting simulated fill" if pending_simulated_fill else (None if v_trade.status == TradeStatus.OPEN else f"simulated fill status: {simulated_fill_status}"),
        }

    def _estimate_paper_fees(self, trade, side, price, quantity):
        fees = self.session_charges.estimate(side, price, quantity)
        status = self.session_charges.validation['status']
        self.logger.info(f"[CHARGES_ESTIMATE] trade={trade.id} side={side} total={fees.total_fees:.2f} status={status}")
        if self.session_manifest is not None:
            try:
                self.session_manifest.record_fee_estimate(
                    self.clock.now(), trade.id, side, price, quantity, fees.to_dict(), status)
            except Exception as exc:
                self.logger.error(f"[CHARGES] Diagnostic capture failed: {type(exc).__name__}")
        return fees.total_fees

    async def _initialize_or_refresh_option_chain(self):
        """Unified method to fetch option chain, update strikes, and manage WebSocket subscriptions."""
        if self.access_token.startswith("REPLAY"):
            return

        refresh_started_at = self.clock.now()
        if self.session_manifest is not None:
            self.session_manifest.record_option_chain_refresh_started(refresh_started_at)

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
        refreshed_chain_labels = set(self.strike_metadata)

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
                        "ltp": 0.0,
                        "last_update_time": None,
                        "type": trade_type.name if hasattr(trade_type, "name") else str(trade_type)
                    }
                if active_key not in sub_keys:
                    sub_keys.append(active_key)

        self._instrument_key_map = {
            item['instrument_key'].replace(':', '|'): item
            for item in self.strike_metadata.values() if item.get('instrument_key')
        }
        for skey, sval in self.strike_metadata.items():
            self.strike_map[skey] = sval['instrument_key']

        pcr = metadata.get('pcr', 0)
        total_call_oi = metadata.get('total_call_oi', 0)
        total_put_oi = metadata.get('total_put_oi', 0)

        print(f"[MARKET] Spot={market_status} | PCR={pcr:.2f} | Subs={len(sub_keys)}")

        # 4. Update Context in Analyzer Instance
        refreshed_at = self.clock.now()
        for label in refreshed_chain_labels:
            details = self.strike_metadata[label]
            if details.get('iv') is not None:
                details['iv_unit'] = 'percent'
            for field in ('delta', 'theta', 'gamma', 'vega', 'iv', 'rho', 'pop'):
                if details.get(field) is not None:
                    details.setdefault('greeks_updated_at', {})[field] = to_ist(refreshed_at).isoformat()
                    details.setdefault('greeks_source', {})[field] = 'CHAIN'
        self.analyzer.update_context(
            symbol_index,
            pcr=pcr,
            oi_data={
                "timestamp": refreshed_at,
                "pcr": pcr,
                "call_oi": total_call_oi,
                "put_oi": total_put_oi
            }
        )
        if self.session_manifest is not None:
            self.session_manifest.record_option_chain_snapshot(
                refresh_started_at=refresh_started_at,
                refreshed_at=refreshed_at,
                symbol=symbol_index,
                expiry=expiry,
                spot_price=market_status,
                pcr=pcr,
                total_call_oi=total_call_oi,
                total_put_oi=total_put_oi,
                strikes=self.strike_metadata,
                successful=bool(chain_data.get("data")),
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
            indicators_data = dict(state.last_indicators) if state.last_indicators else {}
            if state.vwap['cum_vol'] > 0:
                indicators_data["vwap"] = float(state.vwap['cum_pv'] / state.vwap['cum_vol'])

            # Calculate indicator freshness
            now_dt = self.clock.now()
            ind_ts = indicators_data.get("timestamp")
            if ind_ts:
                try:
                    if isinstance(ind_ts, str):
                        ind_dt = datetime.fromisoformat(ind_ts)
                    elif isinstance(ind_ts, (int, float)):
                        ind_dt = datetime.fromtimestamp(ind_ts / 1000 if ind_ts > 1e11 else ind_ts)
                    else:
                        ind_dt = ind_ts
                    if hasattr(ind_dt, "tzinfo") and ind_dt.tzinfo:
                        ind_dt = ind_dt.replace(tzinfo=None)
                    if hasattr(now_dt, "tzinfo") and now_dt.tzinfo:
                        now_dt = now_dt.replace(tzinfo=None)
                    ind_age_seconds = max((now_dt - ind_dt).total_seconds(), 0.0)
                except Exception:
                    ind_age_seconds = 0.0
            else:
                ind_age_seconds = 999.0

            indicators_data["indicators_age_seconds"] = ind_age_seconds
            indicators_data["indicators_stale"] = ind_age_seconds > 180.0

            decision, rejection_reason = normalize_decision_outcome(state.last_rejection_reason)
            snapshot = {
                "user_id": self.user_id,
                "timestamp": self.clock.now(),
                "symbol": symbol_index,
                "pcr": float(pcr),
                "spot_price": float(market_status),
                "cpr": state.cpr if state.cpr.get('pivot', 0) > 0 else None,
                "indicators": indicators_data,
                "decision": decision,
                "rejection_reason": rejection_reason
            }

            await self._persist_snapshot(snapshot, timeout_sec=0.5)

    async def _refresh_option_chain_eagerly(self):
        """Helper to force an early refresh of the option chain due to sudden price movement."""
        self.logger.info("Eager Option Chain Refresh Triggered.")
        try:
            await self._initialize_or_refresh_option_chain()
        except Exception as e:
            if self.session_manifest is not None:
                self.session_manifest.record_option_chain_refresh_failed(self.clock.now(), type(e).__name__)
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
                if self.session_manifest is not None:
                    self.session_manifest.record_option_chain_refresh_failed(self.clock.now(), type(e).__name__)
                self.logger.exception("Option Chain Loop Error")
                await asyncio.sleep(60)

    async def check_watchdog(self, now: Optional[datetime] = None) -> Dict[str, any]:
        """
        Observational heartbeat and gap detection check.
        Inspects tick arrival, candle ingestion, and evaluation freshness.
        Purely diagnostic — does not modify trade state, cancel orders, or trigger automated interventions.
        """
        now = now or self.clock.now()
        ws_connected = self.ws_client.is_connected if self.ws_client else False

        tick_gap_sec = (now - self.last_tick_time).total_seconds() if self.last_tick_time else 999.0
        candle_gap_sec = (now - self.last_candle_time).total_seconds() if self.last_candle_time else 999.0
        eval_gap_sec = (now - self.last_evaluation_time).total_seconds() if self.last_evaluation_time else 999.0

        is_market_hours = False
        if now:
            ist_time = to_ist(now).time() if hasattr(now, "tzinfo") and now.tzinfo else now.time()
            is_market_hours = time(9, 15) <= ist_time <= time(15, 30)

        status = "HEALTHY"
        gap_detected = False
        gap_details = []

        if is_market_hours:
            if self.last_tick_time is not None and tick_gap_sec > self.tick_gap_threshold_sec:
                gap_detected = True
                status = "FEED_GAP"
                gap_details.append(f"No ticks for {tick_gap_sec:.1f}s (threshold: {self.tick_gap_threshold_sec:.0f}s)")
            if self.last_evaluation_time is not None and eval_gap_sec > self.eval_gap_threshold_sec:
                gap_detected = True
                status = "EVALUATION_GAP" if status == "HEALTHY" else "FEED_AND_EVALUATION_GAP"
                gap_details.append(f"No evaluations for {eval_gap_sec:.1f}s (threshold: {self.eval_gap_threshold_sec:.0f}s)")

        active_trade_str = (
            f"{self.active_trade.trade.symbol} ({self.active_trade.trade.trade_type.name if hasattr(self.active_trade.trade.trade_type, 'name') else str(self.active_trade.trade.trade_type)}, "
            f"Entry: {self.active_trade.entry_price}, SL: {self.active_trade.current_sl})"
            if self.active_trade else "NONE"
        )

        diag_report = {
            "timestamp": now,
            "status": status,
            "gap_detected": gap_detected,
            "is_market_hours": is_market_hours,
            "ws_connected": ws_connected,
            "tick_gap_seconds": tick_gap_sec,
            "candle_gap_seconds": candle_gap_sec,
            "eval_gap_seconds": eval_gap_sec,
            "ticks_count": self.ticks_count,
            "candles_count": self.candles_count,
            "evaluations_count": self.evaluations_count,
            "active_trade": active_trade_str,
            "gap_details": gap_details,
            "pending_persistence_count": len(self._pending_trade_persistence),
            "persistence_outbox_healthy": len(self._pending_trade_persistence) == 0
        }

        if gap_detected:
            self.logger.warning(
                f"[WATCHDOG] ⚠️ {status} DETECTED at {now.strftime('%H:%M:%S')}: "
                f"{', '.join(gap_details)} | WS: {'CONNECTED' if ws_connected else 'DISCONNECTED'} | "
                f"Active Trade: {active_trade_str}"
            )
        else:
            self.logger.info(
                f"[HEARTBEAT] 💓 System healthy | Time: {now.strftime('%H:%M:%S')} | "
                f"Ticks: {self.ticks_count} | Evals: {self.evaluations_count} | "
                f"Active Trade: {active_trade_str} | WS: {'CONNECTED' if ws_connected else 'DISCONNECTED'}"
            )

        return diag_report

    async def watchdog_loop(self):
        """
        Background periodic watchdog loop.
        Runs every `watchdog_interval_sec` (default: 60s) during live trading.
        Emits heartbeat logs and flags feed/evaluation gaps diagnostically.
        """
        self.logger.info(f"[WATCHDOG] Starting Observational Watchdog Loop (Interval: {self.watchdog_interval_sec}s)")
        while self.is_active:
            try:
                await self.check_watchdog()
                await asyncio.sleep(self.watchdog_interval_sec)
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.exception(f"[WATCHDOG] Error in watchdog loop: {e}")
                await asyncio.sleep(10)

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

        if self._memory_db is None and not self.access_token.startswith("REPLAY"):
            try:
                session_date = self.clock.now().date().isoformat()
                self.session_manifest = SessionManifestRecorder(
                    output_root=self.config.get("RECORDER_OUTPUT_PATH", "data/market_data"),
                    session_date=session_date,
                    user_id=self.user_id,
                    diagnostic_interval_seconds=self.config.get(
                        "MANIFEST_DIAGNOSTIC_INTERVAL_SECONDS", 60.0
                    ),
                )
                manifest_path = self.session_manifest.start(
                    started_at=self.clock.now(),
                    target_symbol=self.target_symbol,
                    effective_config=self._effective_session_config(),
                )
                self.logger.info(f"[SESSION_MANIFEST] Recording live session context to {manifest_path}")
            except Exception as manifest_ex:
                self.session_manifest = None
                self.logger.error(f"[SESSION_MANIFEST] Could not start manifest recording: {type(manifest_ex).__name__}")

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
            pending_price = await db.trades.find_one({
                "user_id": self.user_id, "created_at": {"$gte": today_start},
                "status": TradeStatus.CLOSED, "exit.ltp_source": "UNAVAILABLE", "exit.price": None})
            if pending_price:
                await self.risk_engine.block_unpriced_entries("Unreconciled exit price on restart")
            open_trade_data = await recoverable_trade(db.trades, self.user_id, today_start)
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
                 if self.session_manifest is not None:
                     self.session_manifest.record_indicator_warmup(self.clock.now(), symbol_index, history)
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
             if self.session_manifest is not None:
                 self.session_manifest.record_option_chain_refresh_failed(self.clock.now(), type(e).__name__)
             self.logger.error(f"Initial option chain fetch failed: {e}")

        # Warmup only: no charge API request is made from the tick/order path.
        if not self.access_token.startswith("REPLAY"):
            candidate = next((m for m in self.strike_metadata.values()
                              if m.get('instrument_key') and float(m.get('ltp') or 0) > 0), {})
            await self.session_charges.validate(
                self.access_token, candidate.get('instrument_key'),
                float(candidate.get('ltp') or 0), self.lot_size)
            self.logger.info(f"[CHARGES] {self.session_charges.validation['status']}; fills use local estimates")
            if self.session_manifest is not None:
                self.session_manifest.record_fee_schedule(self.clock.now(), self.session_charges.snapshot())

        # Start WebSocket in background task
        ws_task = asyncio.create_task(self.ws_client.start())
        self.bg_tasks.append(ws_task)

        # Start Option Chain Loop
        chain_task = asyncio.create_task(self.update_option_chain_loop())
        self.bg_tasks.append(chain_task)

        # Start Watchdog Heartbeat Loop (Observational Telemetry)
        watchdog_task = asyncio.create_task(self.watchdog_loop())
        self.bg_tasks.append(watchdog_task)

        # Start Dedicated Persistence Outbox Worker
        persistence_task = asyncio.create_task(self._persistence_worker_loop())
        self.bg_tasks.append(persistence_task)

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
            if hasattr(self.recorder, "aclose"):
                await self.recorder.aclose()
            else:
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
            unclosed_trades = await unclosed_logical_trades(
                db.trades, self.user_id, to_ist(self.clock.now()).date())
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
        if self.bg_tasks:
            await asyncio.gather(*self.bg_tasks, return_exceptions=True)
        self.bg_tasks = []

        if self.session_manifest is not None:
            self.session_manifest.close(self.clock.now())
            self.session_manifest = None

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
            trader = self.active_traders[user_id]
            if trader.session_manifest is not None:
                trader.session_manifest.record_config_change(
                    trader.clock.now(), trader._effective_session_config()
                )
            print(f"[OK] Updated settings for {user_id}")
        else:
            print(f"[WARN] User {user_id} not active, cannot update settings")

# Global instance
trading_manager = TradingManager()
