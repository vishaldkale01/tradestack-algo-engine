import asyncio
from motor.motor_asyncio import AsyncIOMotorClient
import os
from dotenv import load_dotenv
from datetime import datetime

load_dotenv()

async def run_query():
    mongodb_uri = os.getenv("MONGODB_URI")
    print(f"Connecting to MongoDB URI: {mongodb_uri}")
    client = AsyncIOMotorClient(mongodb_uri)
    db = client.get_default_database()
    
    print("Collections available:")
    cols = await db.list_collection_names()
    print(cols)
    
    # 2026-06-01T09:40:00 to 2026-06-01T10:15:00 UTC (The log times are local: 09:45:31 to 10:05:15)
    # Wait, local time in ADD_METADATA is 20:44:58+05:30.
    # So local time is UTC + 5h30m.
    # Let's check entry time in user trade JSON:
    # "time": { "$date": "2026-06-01T09:44:00.000Z" } (Which is 09:44:00 UTC, i.e., 15:14:00 local time).
    # Wait! In the logs, the time is:
    # [2026-06-01 09:45:31.748] [Trader] ... SIGNAL: BUY_PUT | IndexPrice: 54189.80
    # Wait! If logs are at 09:45:31, and entry date in MongoDB is "2026-06-01T09:44:00.000Z",
    # that means logs are printed in UTC time, not local time!
    # Yes! Log timestamps are 09:45:31 to 10:05:15.
    # So we can search for MongoDB documents with timestamp around 09:40:00 to 10:15:00 UTC.
    start_time = datetime(2026, 6, 1, 9, 40)
    end_time = datetime(2026, 6, 1, 10, 15)
    
    # Query trades
    print("\n--- Querying trades from MongoDB ---")
    cursor = db.trades.find({
        "created_at": {"$gte": start_time, "$lte": end_time}
    })
    trades = await cursor.to_list(length=10)
    for t in trades:
        print(f"Trade ID: {t.get('id')}")
        print(f"Symbol: {t.get('symbol')}")
        print(f"Label: {t.get('label')}")
        print(f"Type: {t.get('trade_type')}")
        print(f"Status: {t.get('status')}")
        print(f"Qty: {t.get('quantity')}")
        print(f"Entry index price: {t.get('entry', {}).get('index_price')}")
        print(f"Entry price: {t.get('entry', {}).get('price')}")
        print(f"Exit price: {t.get('exit', {}).get('price')}")
        print(f"PnL Absolute: {t.get('pnl', {}).get('absolute')}")
        print(f"Initial SL: {t.get('risk_params', {}).get('initial_sl')}")
        print(f"Trailing SL: {t.get('risk_params', {}).get('trailing_sl')}")
        print(f"Target: {t.get('risk_params', {}).get('target')}")

if __name__ == "__main__":
    asyncio.run(run_query())
