"""
app/services/crash_recovery_service.py
---------------------------------------
Encapsulates the startup logic for recovering an active trade from the database
when the service restarts unexpectedly.

Extracted from UserTrader.start() to improve maintainability and testability.
"""

from datetime import datetime
from typing import Optional
from app.database import get_database
from app.models.trade import VirtualTrade, TradeStatus
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.utils.logger import CustomLogger


class CrashRecoveryService:
    """
    On service startup, query MongoDB for any unclosed trades belonging to the
    current user session and reconstruct the ActiveTradeContext so trading can
    resume without data loss.
    """

    def __init__(self, user_id: str, config: dict, logger: CustomLogger):
        self.user_id = user_id
        self.config = config
        self.logger = logger

    async def recover_active_trade(self) -> Optional[ActiveTradeContext]:
        """
        Look for an open trade in MongoDB (created today) and restore its context.

        Returns:
            ActiveTradeContext if a trade is found and restored, else None.
        """
        try:
            db = await get_database()
            today_start = datetime.combine(datetime.today(), datetime.min.time())
            open_trade_data = await db.trades.find_one(
                {
                    "user_id": self.user_id,
                    "status": {
                        "$nin": [
                            TradeStatus.CLOSED,
                            TradeStatus.REJECTED,
                            TradeStatus.CANCELLED,
                            TradeStatus.ERROR,
                        ]
                    },
                    "created_at": {"$gte": today_start},
                },
                sort=[("created_at", -1)],
            )

            if not open_trade_data:
                return None

            self.logger.mandatory(
                f"CRASH RECOVERY: Found active trade for {self.user_id}. Restoring context..."
            )

            recovered_trade = VirtualTrade.model_validate(open_trade_data)

            context = ActiveTradeContext(
                recovered_trade,
                # Fallback ATR if not stored separately
                atr=recovered_trade.risk_params.initial_sl if recovered_trade.risk_params.initial_sl else 100,
                sl=recovered_trade.risk_params.trailing_sl,
                target=recovered_trade.risk_params.target,
                entry_order_id=recovered_trade.entry.order_id,
                target_action=self.config.get("TARGET_ACTION", "TRAIL"),
            )

            self.logger.info(
                f"Successfully recovered active trade {recovered_trade.id} for "
                f"{recovered_trade.symbol}. Resuming Trailing SL at {context.current_sl}"
            )
            return context

        except Exception:
            self.logger.exception("CRASH RECOVERY Failed")
            return None
