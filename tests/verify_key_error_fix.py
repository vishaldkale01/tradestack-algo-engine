import asyncio
from datetime import datetime
from unittest.mock import MagicMock
from app.services.trading_manager import UserTrader

async def test_key_error_fix():
    print("Testing KeyError: 'open' fix...")
    
    # Mock dependencies
    config = {"DEBUG_MODE": True}
    trader = UserTrader("test_user", "test_token", config)
    trader.logger = MagicMock()
    
    # Simulate a problematic message where one candle is incomplete
    message = {
        "feeds": {
            "NSE_INDEX|Nifty Bank": {
                "ff": {
                    "marketOHLC": {
                        "ohlc": [
                            {
                                "interval": "1d",
                                "open": 61234.5,
                                "high": 61500.0,
                                "low": 61100.0,
                                "close": 61200.0,
                                "ts": "1771957800000"
                            },
                            {"interval": "I1"} # This is what caused the crash
                        ]
                    }
                }
            }
        }
    }
    
    try:
        await trader.on_market_data(message)
        print("[SUCCESS] on_market_data handled incomplete OHLC data without crashing.")
    except KeyError as e:
        print(f"[FAILED] KeyError still raised: {e}")
    except Exception as e:
        print(f"[FAILED] Unexpected error: {e}")

if __name__ == "__main__":
    asyncio.run(test_key_error_fix())
