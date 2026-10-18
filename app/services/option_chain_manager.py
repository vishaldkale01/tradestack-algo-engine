"""
app/services/option_chain_manager.py
--------------------------------------
Manages all option chain operations for a user's trading session:
  - Fetching spot price, next expiry, and option chain data
  - Extracting and caching target strikes with PCR/OI
  - Delta-based strike selection
  - WebSocket subscription management
  - Persisting market snapshots to MongoDB

Extracted from UserTrader to reduce the size and complexity of trading_manager.py.
"""

import asyncio
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from app.database import get_database
from app.analyzer.decision_outcome import normalize_decision_outcome
from app.services.market_data_service import MarketDataService
from app.utils.logger import CustomLogger
from app.utils.clock import IClock, system_clock


class OptionChainManager:
    """
    Handles all option-chain lifecycle concerns for one UserTrader instance.

    Attributes:
        strike_metadata: Full metadata dict (instrument_key, ltp, delta, type, …) keyed by label.
        strike_map:      Simplified label → instrument_key mapping.
    """

    def __init__(
        self,
        user_id: str,
        target_symbol: str,
        market_data_service: MarketDataService,
        ws_client,           # UpstoxWebSocket — injected to avoid circular import
        analyzer,            # TrendAnalyzer — injected
        config: dict,
        logger: CustomLogger,
        clock: Optional[IClock] = None,
    ):
        self.user_id = user_id
        self.target_symbol = target_symbol
        self.market_data_service = market_data_service
        self.ws_client = ws_client
        self.analyzer = analyzer
        self.config = config
        self.logger = logger
        self.clock = clock or system_clock

        self.strike_metadata: Dict[str, dict] = {}
        self.strike_map: Dict[str, str] = {}

    # ------------------------------------------------------------------
    # Core refresh
    # ------------------------------------------------------------------

    async def refresh(self, active_trade=None) -> List[str]:
        """
        Fetch the latest option chain, update strike maps and WebSocket subscriptions.

        Args:
            active_trade: The currently active ActiveTradeContext (if any), so its
                          strike is preserved across chain refreshes.

        Returns:
            List of instrument keys that were subscribed.
        """
        symbol_index = self.target_symbol
        step = 100 if "Bank" in symbol_index else 50

        symbol_index_norm = self.market_data_service.normalize_instrument_key(symbol_index)

        # 1. Get Spot Price
        market_status = await self.market_data_service.get_market_status(symbol_index_norm)
        if not market_status or market_status == 0:
            state = self.analyzer._get_state(symbol_index)
            if state and state.candles:
                market_status = state.candles[-1]['close']
                print(f"[INFO] LTP API returned 0. Using fallback from last candle: {market_status}")
            else:
                raise ValueError(f"Market Status for {symbol_index_norm} is 0 and no fallback available.")

        # 2. Fetch Option Chain
        expiry = await self.market_data_service.get_next_expiry(symbol_index_norm)
        chain_data = await self.market_data_service.fetch_option_chain(symbol_index_norm, expiry)

        # 3. Extract Strikes & PCR
        sub_keys, metadata = self.market_data_service.extract_target_strikes(
            chain_data, market_status, step=step
        )

        if not sub_keys and chain_data.get('data'):
            avail = [str(x['strike_price']) for x in chain_data['data'][:5]]
            print(f"[DEBUG] Chain found but no strikes near {market_status}. Available: {', '.join(avail)}...")

        # 4. Update local strike maps (preserve active trade's strike)
        old_metadata = self.strike_metadata.copy()
        self.strike_metadata = metadata.get('strikes', {})

        if active_trade and active_trade.trade.label:
            active_label = active_trade.trade.label
            active_key = active_trade.trade.symbol
            if active_label not in self.strike_metadata:
                self.logger.info(f"Preserving active trade strike {active_label} in metadata")
                if active_label in old_metadata:
                    self.strike_metadata[active_label] = old_metadata[active_label]
                else:
                    trade_type = active_trade.trade.trade_type
                    self.strike_metadata[active_label] = {
                        "instrument_key": active_key,
                        "ltp": 0.0,
                        "last_update_time": None,
                        "type": trade_type.name if hasattr(trade_type, "name") else str(trade_type),
                    }
                if active_key not in sub_keys:
                    sub_keys.append(active_key)

        for skey, sval in self.strike_metadata.items():
            self.strike_map[skey] = sval['instrument_key']

        pcr = metadata.get('pcr', 0)
        total_call_oi = metadata.get('total_call_oi', 0)
        total_put_oi = metadata.get('total_put_oi', 0)

        print(f"[MARKET] Spot={market_status} | PCR={pcr:.2f} | Subs={len(sub_keys)}")

        # 5. Update Analyzer Context (OI/PCR)
        self.analyzer.update_context(
            symbol_index,
            pcr=pcr,
            oi_data={
                "timestamp": self.clock.now(),
                "pcr": pcr,
                "call_oi": total_call_oi,
                "put_oi": total_put_oi,
            },
        )

        # 6. Update WebSocket Subscriptions
        all_keys = [symbol_index] + sub_keys
        if self.ws_client:
            if self.ws_client.is_connected:
                self.ws_client.subscribe(all_keys, mode="full")
            else:
                print(f"[WARN] WebSocket for {self.user_id} not connected. Skipping subscription update.")

        # 7. Persist Market Snapshot
        state = self.analyzer._get_state(symbol_index)
        if state:
            db = await get_database()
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
                "rejection_reason": rejection_reason,
            }
            await db.snapshots.insert_one(snapshot)

        return sub_keys

    # ------------------------------------------------------------------
    # Strike Selection
    # ------------------------------------------------------------------

    def select_strike(self, option_type: str, target_delta: float = 0.65) -> Tuple[Optional[str], str]:
        """
        Select the instrument key closest to the target delta.

        Returns:
            Tuple of (instrument_key, label). Both are None/"" if no match found.
        """
        best_diff = 1.0
        strike_key = None
        strike_label = "ATM"

        for label, details in self.strike_metadata.items():
            if details['type'] == option_type:
                delta_raw = details.get('delta')
                if delta_raw is None or delta_raw == 0:
                    continue
                delta = abs(delta_raw)
                diff = abs(delta - target_delta)
                if diff < best_diff:
                    best_diff = diff
                    strike_key = details['instrument_key']
                    strike_label = label

        return strike_key, strike_label

    def select_strike_fallback(
        self, entry_price: float, option_type: str, confidence: int
    ) -> Tuple[Optional[str], str]:
        """
        Rounding-based fallback strike selection when delta data is unavailable.

        Returns:
            Tuple of (instrument_key, label).
        """
        base_strike = round(entry_price / 100) * 100
        offset = 0 if confidence >= 7 else 1
        if option_type == "CE":
            target_strike = base_strike + (offset * 100)
        else:
            target_strike = base_strike - (offset * 100)

        strike_label = f"{target_strike}_{option_type}"
        instrument_key = self.strike_map.get(strike_label)
        return instrument_key, strike_label

    def update_ltp(self, instrument_key: str, ltp: float, depth: list = None, last_update_time=None):
        """Update LTP (and optionally market depth) for a strike in the metadata cache."""
        for label, meta in self.strike_metadata.items():
            if meta.get('instrument_key') == instrument_key:
                meta['ltp'] = ltp
                meta['last_update_time'] = last_update_time or self.clock.now()
                if depth is not None:
                    meta['depth'] = depth
                break
