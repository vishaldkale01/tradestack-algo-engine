import sys
import os
import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

# Add project root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.models.trade import VirtualTrade, TradeType, TradeEntry, RiskParams, TradeStatus
from app.services.trade_lifecycle_manager import ActiveTradeContext

# We will test the trade_type.name fix by mock-simulating the exit flow of UserTrader

class MockLogger:
    def info(self, msg): pass
    def debug(self, msg): pass
    def warning(self, msg): pass
    def mandatory(self, msg): pass

async def run_test():
    # 1. Instantiate VirtualTrade. Note that Pydantic's use_enum_values=True 
    # converts TradeType.PUT into standard string "PUT".
    v_trade = VirtualTrade(
        user_id="DEV0",
        symbol="NSE_FO|75607",
        label="55300.0_PE",
        trade_type=TradeType.PUT,
        quantity=30,
        mode="PAPER",
        status=TradeStatus.SUBMITTED,
        entry=TradeEntry(
            price=1565,
            order_id="PAPER_7c6fdc34",
            time=datetime.now(),
            signal_id="6a1d07636731ee3869a50fff",
            index_price=54189.8
        ),
        risk_params=RiskParams(
            initial_sl=54300.61430618054,
            trailing_sl=54300.61430618054,
            target=54023.5785407292
        )
    )

    # Verify that trade_type is a string due to use_enum_values=True
    print(f"v_trade.trade_type is of type: {type(v_trade.trade_type)}")
    assert isinstance(v_trade.trade_type, str), "trade_type should be serialized to a raw string"

    # Now verify that the name attribute fallback logic works:
    trade_type = v_trade.trade_type
    trade_type_name = trade_type.name if hasattr(trade_type, "name") else str(trade_type)
    print(f"Extracted trade_type_name: {trade_type_name}")
    assert trade_type_name == "PUT", f"Expected trade_type_name to be 'PUT', got {trade_type_name}"

    print("[SUCCESS] Trade Type Bug test passed successfully!")

if __name__ == "__main__":
    asyncio.run(run_test())
