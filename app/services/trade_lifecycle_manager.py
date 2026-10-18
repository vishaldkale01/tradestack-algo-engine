from datetime import datetime
from typing import Dict, Tuple, Optional
from app.models.trade import VirtualTrade, TradeStatus, TradeType

class ActiveTradeContext:
    def __init__(self, trade: VirtualTrade, atr: float, sl: float, target: float, entry_order_id: str = None, target_action: str = "TRAIL"):
        self.trade = trade
        self.atr = atr
        self.current_sl = sl
        self.target = target
        self.target_action = target_action
        
        # Order Tracking
        self.entry_order_id = entry_order_id
        self.sl_order_id: Optional[str] = None
        self.exit_order_id: Optional[str] = None
        
        # State
        self.highest_mfe = 0.0 # Max Favorable Excursion (Points)
        self.is_partial_booked = False
        self.be_moved = False
        self.trailing_active = False
        self.target_reached = False
        
        # For trailing logic
        self.entry_price = trade.entry.price or 0.0 # This is OPTION entry price
        self.index_entry_price = trade.entry.index_price or 0.0 # This is INDEX entry price
        
    def update(self, current_price: float, high: float, low: float) -> Dict:
        """
        Update trade state per tick/candle.
        Returns Dict of actions e.g. {"action": "UPDATE_SL", "price": ...} or {"action": "EXIT", ...}
        """
        actions = {}
        
        # Check if target is reached
        if not self.target_reached and self.target and self.target > 0:
            if self.trade.trade_type == TradeType.CALL and current_price >= self.target:
                if self.target_action == "HARD_EXIT":
                    return {"action": "EXIT_ALL", "reason": "TARGET_HIT", "price": current_price}
                else:
                    self.target_reached = True
                    actions["log"] = "Target Reached. Tightening Trailing Stop."
            elif self.trade.trade_type == TradeType.PUT and current_price <= self.target:
                if self.target_action == "HARD_EXIT":
                    return {"action": "EXIT_ALL", "reason": "TARGET_HIT", "price": current_price}
                else:
                    self.target_reached = True
                    actions["log"] = "Target Reached. Tightening Trailing Stop."

        # 0. Check Hit SL
        if self.trade.trade_type == TradeType.CALL:
            if current_price <= self.current_sl:
                if self.target_reached:
                    reason = "TARGET_TRAIL_HIT"
                elif self.trailing_active and self.current_sl != self.index_entry_price:
                    reason = "TRAILING_STOP_LOSS"
                elif self.is_partial_booked and self.current_sl > self.index_entry_price:
                    reason = "PROFIT_LOCK"
                elif self.be_moved:
                    reason = "BREAK_EVEN"
                else:
                    reason = "STOP_LOSS"
                return {"action": "EXIT_ALL", "reason": reason, "price": self.current_sl}
        else:
            if current_price >= self.current_sl:
                if self.target_reached:
                    reason = "TARGET_TRAIL_HIT"
                elif self.trailing_active and self.current_sl != self.index_entry_price:
                    reason = "TRAILING_STOP_LOSS"
                elif self.is_partial_booked and self.current_sl < self.index_entry_price:
                    reason = "PROFIT_LOCK"
                elif self.be_moved:
                    reason = "BREAK_EVEN"
                else:
                    reason = "STOP_LOSS"
                return {"action": "EXIT_ALL", "reason": reason, "price": self.current_sl}
                 
        # Calculate MFE (Points in favor) using INDEX price
        if self.trade.trade_type == TradeType.CALL:
            mfe = current_price - self.index_entry_price
        else:
            mfe = self.index_entry_price - current_price
            
        if mfe > self.highest_mfe:
            self.highest_mfe = mfe
        
        # 1. Break-even protection (At 1.0 ATR)
        if not self.be_moved and mfe >= self.atr:
            self.be_moved = True
            if self.trade.trade_type == TradeType.CALL:
                be_sl = max(self.current_sl, self.index_entry_price)
            else:
                be_sl = min(self.current_sl, self.index_entry_price)

            if be_sl != self.current_sl:
                self.current_sl = be_sl
                actions["update_sl"] = self.current_sl
                actions["log"] = f"Moved SL to Break-Even {self.current_sl:.2f} (1.0 ATR Reached)"

        # 2. Partial Exit & Single-Lot Profit Lock Milestone (At 1.2 ATR)
        if not self.is_partial_booked and mfe >= (1.2 * self.atr):
            self.is_partial_booked = True
            actions["partial_exit"] = 0.5  # 50% for multi-lot positions
            
            # For all positions (including 1-lot accounts), lock in +0.3 ATR profit floor into SL
            if self.trade.trade_type == TradeType.CALL:
                lock_sl = self.index_entry_price + (0.3 * self.atr)
                if lock_sl > self.current_sl:
                    self.current_sl = lock_sl
                    actions["update_sl"] = self.current_sl
                    actions["log"] = f"Virtual Profit Lock Activated (+1.2 ATR MFE) -> SL moved to profit zone {self.current_sl:.2f} (+0.3 ATR)"
            else:  # PUT
                lock_sl = self.index_entry_price - (0.3 * self.atr)
                if lock_sl < self.current_sl:
                    self.current_sl = lock_sl
                    actions["update_sl"] = self.current_sl
                    actions["log"] = f"Virtual Profit Lock Activated (+1.2 ATR MFE) -> SL moved to profit zone {self.current_sl:.2f} (+0.3 ATR)"

        # 3. Trailing Stop (Starts at 1.5 ATR for strict momentum)
        if mfe >= (1.5 * self.atr):
            self.trailing_active = True

        if self.trailing_active:
            # 0.8 * ATR post-target gives breathing room against 1m wicks; 1.2 * ATR standard during run
            atr_buffer = 0.8 * self.atr if self.target_reached else 1.2 * self.atr

            if self.trade.trade_type == TradeType.CALL:
                vol_trail_sl = current_price - atr_buffer
                min_floor = self.index_entry_price + (0.3 * self.atr) if self.be_moved else self.current_sl
                new_sl = max(self.current_sl, vol_trail_sl, min_floor)
            else:  # PUT
                vol_trail_sl = current_price + atr_buffer
                max_ceiling = self.index_entry_price - (0.3 * self.atr) if self.be_moved else self.current_sl
                new_sl = min(self.current_sl, vol_trail_sl, max_ceiling)

            if new_sl != self.current_sl:
                self.current_sl = new_sl
                actions["update_sl"] = self.current_sl
                actions["log"] = f"Trailing SL Updated to {new_sl:.2f} (Vol-Trail: {atr_buffer:.1f} pt buffer)"

        return actions
