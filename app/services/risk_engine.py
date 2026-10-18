import json
from datetime import datetime, timedelta
from typing import Tuple, Optional
from app.services.redis_manager import redis_manager
from app.utils.clock import IClock, system_clock

class RiskEngine:
    """
    Redis-backed Risk Management Engine.
    Persists:
    - Daily Trade Count
    - Daily PnL
    - Kill Switch Status
    """
    
    def __init__(
        self,
        user_id: str,
        total_capital: float = 100000.0,
        max_risk_per_trade_pct: float = 0.02,
        max_daily_loss_pct: float = 0.05,
        clock: Optional[IClock] = None,
        in_memory: bool = False
    ):
        self.user_id = user_id
        self.total_capital = total_capital
        self.max_risk_per_trade_pct = max_risk_per_trade_pct
        self.max_daily_loss_pct = max_daily_loss_pct
        self.clock = clock or system_clock
        self.in_memory = in_memory
        self._local_stats = {"trades": 0, "pnl": 0.0, "locked": False}
        self._local_lock_until = None
        self._unpriced_blocked = False
        
        # Redis Keys
        today_str = self.clock.now().strftime("%Y-%m-%d")
        self.KEY_PREFIX = f"risk:{user_id}:{today_str}"
        self.KEY_TRADES = f"{self.KEY_PREFIX}:trades"
        self.KEY_PNL = f"{self.KEY_PREFIX}:pnl"
        self.KEY_LOCKED = f"{self.KEY_PREFIX}:locked"
        self.KEY_UNPRICED = f"{self.KEY_PREFIX}:unpriced_exit_block"

    async def _ensure_connection(self):
        if self.in_memory:
            return
        if not redis_manager.redis:
            await redis_manager.connect()

    async def get_stats(self) -> dict:
        """Fetch current risk stats from Redis or local in-memory store"""
        if self.in_memory:
            if self._local_lock_until and self.clock.now() >= self._local_lock_until:
                self._local_stats["locked"] = False
                self._local_lock_until = None
            return {**self._local_stats, "locked": self._local_stats["locked"] or self._unpriced_blocked}

        await self._ensure_connection()
        
        trades = await redis_manager.redis.get(self.KEY_TRADES) or 0
        pnl = await redis_manager.redis.get(self.KEY_PNL) or 0.0
        locked = await redis_manager.redis.get(self.KEY_LOCKED) or "0"
        unpriced_block = await redis_manager.redis.get(self.KEY_UNPRICED)
        
        local_locked = bool(self._local_lock_until and self.clock.now() < self._local_lock_until)
        if not local_locked:
            self._local_stats["locked"] = False
            self._local_lock_until = None
        return {
            "trades": int(trades),
            "pnl": float(pnl),
            "locked": locked == "1" or local_locked or self._unpriced_blocked or unpriced_block == "1"
        }

    async def can_trade(self) -> Tuple[bool, str]:
        """Check if a new trade is allowed based on global capital drawdown"""
        stats = await self.get_stats()
        
        if stats["locked"]:
            return False, "[ALERT] KILL SWITCH ACTIVE (Locked)"
            
        max_daily_loss = self.total_capital * self.max_daily_loss_pct
            
        if stats["pnl"] <= -max_daily_loss:
            # Auto-lock if not already locked
            await self.lock_trading("Max Daily Drawdown Hit")
            return False, f"Max Daily Drawdown Reached ({stats['pnl']})"
            
        return True, "OK"
        
    def calculate_trade_size(self, entry_price: float, stop_loss_price: float, current_pnl: float = 0.0) -> int:
        """
        Dynamically calculate the trade size ensuring max hit is between 2% and 5% of total capital.
        """
        if entry_price <= 0 or stop_loss_price <= 0 or entry_price == stop_loss_price:
            return 0
            
        active_capital = self.total_capital + current_pnl
        if active_capital <= 0:
            return 0
            
        max_loss_allowed = active_capital * self.max_risk_per_trade_pct
        risk_per_share = abs(entry_price - stop_loss_price)
        
        if risk_per_share == 0:
            return 0
            
        quantity = int(max_loss_allowed / risk_per_share)
        return max(0, quantity)

    async def record_trade(self, pnl: float):
        """Update stats after a trade closes"""
        if self.in_memory:
            self._local_stats["trades"] += 1
            self._local_stats["pnl"] += float(pnl)
            max_daily_loss = self.total_capital * self.max_daily_loss_pct
            if self._local_stats["pnl"] <= -max_daily_loss:
                await self.lock_trading(f"Capital Drawdown Limit Hit: {self._local_stats['pnl']}")
            return

        await self._ensure_connection()
        
        # Increment trade count
        await redis_manager.redis.incr(self.KEY_TRADES)
        await redis_manager.redis.expire(self.KEY_TRADES, 86400) # 24 hours
        
        # Update PnL (Redis has no incrbyfloat, so we read-mod-write or use lua, 
        # but for simple atomic need: incrbyfloat is supported in newer redis-py/server)
        await redis_manager.redis.incrbyfloat(self.KEY_PNL, float(pnl))
        await redis_manager.redis.expire(self.KEY_PNL, 86400) # 24 hours
        
        # Check Stop Loss immediately
        new_pnl = float(await redis_manager.redis.get(self.KEY_PNL))
        max_daily_loss = self.total_capital * self.max_daily_loss_pct
        if new_pnl <= -max_daily_loss:
            await self.lock_trading(f"Capital Drawdown Limit Hit: {new_pnl}")

    async def block_unpriced_entries(self, reason="Exit price unavailable; reconcile before resuming"):
        """Block entries for the affected trading session until reconciliation."""
        self._unpriced_blocked = True
        if not self.in_memory:
            await self._ensure_connection()
            await redis_manager.redis.set(self.KEY_UNPRICED, "1")
        await self.lock_trading(reason)

    async def record_unpriced_trade(self):
        """Count the exit once, leave P&L unknown, and persist the entry block."""
        await self.block_unpriced_entries()
        if self.in_memory:
            self._local_stats['trades'] += 1
        else:
            await redis_manager.redis.incr(self.KEY_TRADES)
            await redis_manager.redis.expire(self.KEY_TRADES, 86400)

    async def lock_trading(self, reason: str = ""):
        """Force enable Kill Switch"""
        self._local_stats["locked"] = True
        self._local_lock_until = self.clock.now() + timedelta(hours=24)
        if self.in_memory:
            self._local_stats["locked"] = True
            print(f"[ALERT] TRADING LOCKED (IN-MEMORY) for {self.user_id}: {reason}")
            return

        await self._ensure_connection()
        await redis_manager.redis.set(self.KEY_LOCKED + ":reason", reason, ex=86400)
        await redis_manager.redis.set(self.KEY_LOCKED, "1")
        await redis_manager.redis.expire(self.KEY_LOCKED, 86400) # 24 hours
        print(f"[ALERT] TRADING LOCKED for {self.user_id}: {reason}")

    async def reset(self):
        """Manual reset (for testing/admin)"""
        if self.in_memory:
            self._local_stats = {"trades": 0, "pnl": 0.0, "locked": False}
            self._local_lock_until = None
            return

        await self._ensure_connection()
        await redis_manager.redis.delete(self.KEY_TRADES, self.KEY_PNL, self.KEY_LOCKED, self.KEY_LOCKED + ":reason")
        self._local_stats["locked"] = False
        self._local_lock_until = None
        # Never clear unresolved-exit blocks from a generic daily risk reset.
