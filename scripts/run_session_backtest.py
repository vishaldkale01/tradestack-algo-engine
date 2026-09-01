import os
import sys
import time
import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock
import pandas as pd
import duckdb

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

from app.analyzer.config import Config, DEFAULT_CONFIG
from app.services.trading_manager import UserTrader
from app.services.parquet_recorder import DuckDBParquetDataSource
from app.utils.logger import CustomLogger

class MockInsertResult:
    def __init__(self):
        import uuid
        self.inserted_id = f"mock_{uuid.uuid4().hex[:8]}"

class BacktestDatabaseMock:
    """In-memory database mock to capture virtual trades without requiring MongoDB."""
    def __init__(self):
        self.trades = self
        self.signals = self
        self.orders = self
        self.logs = self
        self.audit = self
        self.recorded_trades = []
        self.recorded_signals = []

    def __getattr__(self, name):
        return self

    async def insert_one(self, doc):
        if "trade_type" in doc or "quantity" in doc:
            self.recorded_trades.append(doc)
        elif "signal" in doc or "setup" in doc:
            self.recorded_signals.append(doc)
        return MockInsertResult()

    async def update_one(self, filter_doc, update_doc, upsert=False):
        trade_id = filter_doc.get("id") or filter_doc.get("entry.order_id")
        for t in self.recorded_trades:
            if t.get("id") == trade_id or t.get("entry", {}).get("order_id") == trade_id:
                if "$set" in update_doc:
                    t.update(update_doc["$set"])
                break

async def run_parquet_backtest(session_date: str = "2026-08-18", speed_multiplier: float = 0.0):
    print("=" * 85)
    print(f"       ULTRA-FAST PARQUET BACKTEST ENGINE: SESSION {session_date}       ")
    print("=" * 85)

    # 1. Setup In-Memory Mock Database
    db_mock = BacktestDatabaseMock()
    
    import app.services.trading_manager as tm
    tm.get_database = AsyncMock(return_value=db_mock)

    # Disable verbose logging during backtest for max replay speed
    CustomLogger._log = lambda *args, **kwargs: None

    # 2. Configure UserTrader with our new defensive defaults
    config = {
        **DEFAULT_CONFIG,
        "ENABLE_MARKET_DATA_RECORDER": False, # Do not re-record during backtesting
        "USE_DUCKDB_PARQUET_RECORDER": False,
        "PAPER_TRADING": True,
        "DEBUG_MODE": False,
        "ENABLE_DYNAMIC_COOLDOWN": True,
        "target_symbol": "NSE_INDEX|Nifty Bank",
        "lots": 1
    }

    user_trader = UserTrader(
        user_id="BACKTEST_DEV0",
        access_token="REPLAY_BACKTEST_TOKEN",
        config=config
    )

    # 3. Setup Strike Maps & Metadata
    strike_mappings = {
        "57000_CE": "NSE_FO|59056",
        "57000_PE": "NSE_FO|59058",
        "57100_CE": "NSE_FO|59077",
        "57100_PE": "NSE_FO|59079",
        "57200_CE": "NSE_FO|59096",
        "57200_PE": "NSE_FO|59098",
        "57300_CE": "NSE_FO|59109",
        "57300_PE": "NSE_FO|59114",
        "57400_CE": "NSE_FO|59119",
        "57400_PE": "NSE_FO|59124",
        "57500_CE": "NSE_FO|59126",
        "57500_PE": "NSE_FO|59128",
        "57600_CE": "NSE_FO|59130",
        "57600_PE": "NSE_FO|59132",
    }
    user_trader.strike_map.update(strike_mappings)

    for label, ikey in strike_mappings.items():
        strike_val = float(label.split("_")[0])
        opt_type = label.split("_")[1]
        user_trader.strike_metadata[label] = {
            "instrument_token": ikey,
            "trading_symbol": ikey,
            "instrument_key": ikey,
            "strike_price": strike_val,
            "instrument_type": opt_type,
            "delta": 0.50 if opt_type == "CE" else -0.50,
            "ltp": 250.0,
            "bid": 249.0,
            "ask": 251.0
        }
        user_trader.strike_metadata[ikey] = user_trader.strike_metadata[label]

    print(f"[BACKTEST] Initialized Trader with {len(user_trader.strike_map)} strike mappings.")

    # Direct fast dispatch callback (bypasses redundant lock overhead in single-threaded backtest)
    async def fast_trading_callback(raw_payload):
        await user_trader._on_market_data_internal(raw_payload)

    # 4. Create DuckDB Parquet Data Source
    replay_source = DuckDBParquetDataSource(
        date=session_date,
        speed_multiplier=speed_multiplier,
        batch_size=50000
    )

    # 5. Bind market data callback
    replay_source.register_callback(fast_trading_callback)

    print(f"\n[BACKTEST] Replaying {session_date} Parquet dataset into UserTrader...")
    sys.stdout.flush()
    start_time = time.time()
    
    await replay_source.start()

    elapsed = time.time() - start_time
    total_ticks = replay_source.processed_records_count
    rate = total_ticks / elapsed if elapsed > 0 else 0

    print(f"\n✅ [BACKTEST COMPLETE] Replayed {total_ticks:,} ticks in {elapsed:.2f}s ({rate:,.0f} ticks/sec)")

    # 6. Extract and Analyze Completed Trades
    completed_trades = [t for t in db_mock.recorded_trades if t.get("status") == "CLOSED"]
    all_trades = db_mock.recorded_trades
    
    print("\n" + "=" * 85)
    print(f"                       BACKTEST TRADE BOOK ({len(completed_trades)} Closed / {len(all_trades)} Total)                     ")
    print("=" * 85)

    trade_rows = []
    for t in all_trades:
        entry = t.get("entry", {})
        exit_info = t.get("exit", {})
        pnl = t.get("pnl", {})
        risk = t.get("risk_params", {})
        results = t.get("result", [{}])
        setup_name = results[0].get("signal_data", {}).get("setup", "UNKNOWN") if results else "UNKNOWN"

        trade_rows.append({
            "order_id": entry.get("order_id", "N/A"),
            "symbol": t.get("symbol", "N/A"),
            "label": t.get("label", "N/A"),
            "type": t.get("trade_type", "N/A"),
            "status": t.get("status", "N/A"),
            "setup": setup_name,
            "entry_time": str(entry.get("time", "N/A"))[:19],
            "entry_price": entry.get("price", 0.0),
            "exit_time": str(exit_info.get("time", "N/A"))[:19],
            "exit_price": exit_info.get("price", 0.0),
            "exit_reason": exit_info.get("reason", "N/A"),
            "pnl_inr": pnl.get("absolute", 0.0),
            "pnl_pts": pnl.get("absolute", 0.0) / 30.0 if t.get("quantity", 30) == 30 else pnl.get("absolute", 0.0) / t.get("quantity", 1)
        })

    if trade_rows:
        df_trades = pd.DataFrame(trade_rows)
        print(df_trades.to_string(index=False))

        # Key Quantitative Metrics
        total_trades = len(df_trades)
        wins = df_trades[df_trades["pnl_inr"] > 0]
        losses = df_trades[df_trades["pnl_inr"] <= 0]
        win_count = len(wins)
        loss_count = len(losses)
        win_rate = (win_count / total_trades) * 100 if total_trades else 0
        gross_profit = wins["pnl_inr"].sum() if not wins.empty else 0
        gross_loss = abs(losses["pnl_inr"].sum()) if not losses.empty else 0
        net_pnl = df_trades["pnl_inr"].sum() if not df_trades.empty else 0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
        avg_win = wins["pnl_inr"].mean() if not wins.empty else 0
        avg_loss = losses["pnl_inr"].mean() if not losses.empty else 0

        print("\n" + "=" * 60)
        print("                 BACKTEST PERFORMANCE REPORT                ")
        print("=" * 60)
        print(f"Total Trades Taken:       {total_trades}")
        print(f"Winning Trades:           {win_count} ({win_rate:.1f}%)")
        print(f"Losing Trades:            {loss_count} ({100-win_rate:.1f}%)")
        print(f"Gross Profit:             Rs. {gross_profit:,.2f}")
        print(f"Gross Loss:               Rs. {gross_loss:,.2f}")
        print(f"Net Realized PnL:         Rs. {net_pnl:,.2f}")
        print(f"Profit Factor:            {profit_factor:.2f}")
        print(f"Average Win:              Rs. {avg_win:,.2f} (+{avg_win/30:.2f} pts)")
        print(f"Average Loss:             Rs. {avg_loss:,.2f} ({avg_loss/30:.2f} pts)")
        print("=" * 60)
    else:
        print("  - Zero trades were taken during this replay backtest.")

if __name__ == "__main__":
    asyncio.run(run_parquet_backtest("2026-08-18", speed_multiplier=0.0))
