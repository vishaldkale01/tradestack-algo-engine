import os
import sys
import argparse
import asyncio
from datetime import datetime

# Add project root to Python path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.market_data_sources import RecordedMarketDataSource
from app.services.trading_manager import UserTrader
from app.utils.logger import CustomLogger

async def run_session_replay(date_str: str, speed: float = 0.0, output_root: str = "data/market_data"):
    """
    Executes a deterministic session tick replay.
    Feeds recorded .jsonl.gz ticks directly into UserTrader.on_market_data
    running the EXACT SAME code path used during live trading.
    """
    logger = CustomLogger("REPLAY_RUNNER")
    logger.mandatory(f"=== STARTING HISTORICAL TICK REPLAY SESSION: {date_str} ===")
    
    session_dir = os.path.join(output_root, date_str)
    stream_path = os.path.join(session_dir, "session_stream.jsonl.gz")
    metadata_path = os.path.join(session_dir, "session_metadata.json")
    
    if not os.path.exists(stream_path):
        logger.error(f"Recorded stream file not found at: {stream_path}")
        return

    # Configuration matching live trading setup
    config = {
        "PAPER_TRADING": True,
        "ENABLE_MARKET_DATA_RECORDER": False, # Disable recorder during replay
        "target_symbol": "NSE_INDEX|Nifty Bank",
        "capital": 100000.0,
        "risk_per_trade": 0.02,
        "DEBUG_MODE": True
    }

    # Instantiate UserTrader & RecordedMarketDataSource
    trader = UserTrader("replay_user", "REPLAY_TOKEN", config)
    replay_source = RecordedMarketDataSource(stream_file_path=stream_path, speed_multiplier=speed)
    
    # Register TradingManager's market data callback
    replay_source.register_callback(trader.on_market_data)
    
    start_time = datetime.now()
    try:
        await replay_source.start()
    except Exception as e:
        logger.exception("Replay execution failed")
    finally:
        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()
        logger.mandatory(f"=== REPLAY COMPLETED ===")
        logger.mandatory(f"  - Total Processed Ticks: {replay_source.processed_records_count:,}")
        logger.mandatory(f"  - Execution Duration:   {duration:.2f} seconds")
        if duration > 0:
            logger.mandatory(f"  - Replay Throughput:    {replay_source.processed_records_count / duration:,.0f} ticks/sec")

def main():
    parser = argparse.ArgumentParser(description="Deterministic Market Data Replay Runner")
    parser.add_argument("--date", type=str, required=True, help="Session date to replay (YYYY-MM-DD)")
    parser.add_argument("--speed", type=float, default=0.0, help="Replay speed multiplier (0.0 = Unthrottled max speed, 1.0 = Real-time)")
    parser.add_argument("--data_dir", type=str, default="data/market_data", help="Root directory containing recorded sessions")
    
    args = parser.parse_args()
    asyncio.run(run_session_replay(args.date, args.speed, args.data_dir))

if __name__ == "__main__":
    main()
