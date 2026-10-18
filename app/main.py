import asyncio
import os
import json
import redis.asyncio as redis
from typing import Literal, Optional
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from dotenv import load_dotenv

from app.database import connect_to_mongo, close_mongo_connection
from app.services.redis_manager import redis_manager
from app.services.trading_manager import trading_manager

# Load environment variables
load_dotenv()

# Initialize FastAPI
app = FastAPI(title="Algo Execution Service", description="Unified Trading & Control Service")

# Redis Config (shared with redis_manager)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")

# --- Models ---
class StartTradingRequest(BaseModel):
    user_id: str
    access_token: str
    capital: float = 100000
    trade_mode: Literal["PAPER", "VIRTUAL"] = "VIRTUAL"
    DEBUG_MODE: bool = False
    USE_AI_VALIDATION: bool = False
    ENABLE_MARKET_DATA_RECORDER: bool = True
    RECORDER_OUTPUT_PATH: str = "data/market_data"

class StopTradingRequest(BaseModel):
    user_id: Optional[str] = None
    access_token: Optional[str] = None

# --- HTTP Endpoints ---

@app.post("/start-trading")
async def start_trading(data: StartTradingRequest):
    """
    Sends START_TRADING command via Redis (Unified Endpoint)
    """
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True)
        command = {
            "action": "START_TRADING",
            "user_id": data.user_id,
            "data": {
                "access_token": data.access_token,
                "strategy_config": {
                    "trade_mode": data.trade_mode,
                    "capital": data.capital,
                    "PAPER_TRADING": data.trade_mode in ["PAPER", "VIRTUAL"],
                    "DEBUG_MODE": data.DEBUG_MODE,
                    "AI_VALIDATION": data.USE_AI_VALIDATION,
                    "ENABLE_HS_TOP": False,
                    "ENABLE_DEPTH_GATING": True,
                    "MIN_DEPTH_QTY": 30,
                    "MAX_SPREAD_WIDTH": 5.0,
                    "ENABLE_MARKET_DATA_RECORDER": data.ENABLE_MARKET_DATA_RECORDER,
                    "USE_DUCKDB_PARQUET_RECORDER": True,
                    "RECORDER_FORMAT": "parquet",
                    "RECORDER_SINK_REDIS_STREAM": False,
                    "REDIS_STREAM_KEY": "stream:market_data",
                    "RECORDER_OUTPUT_PATH": data.RECORDER_OUTPUT_PATH,
                    "RECORDER_BUFFER_SIZE": 50000
                }
            }
        }
        await r.publish("trading:commands", json.dumps(command))
        await r.close()
        return {"status": "success", "message": f"Start command sent for {data.user_id}"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/stop-trading")
async def stop_trading(
    data: Optional[StopTradingRequest] = None,
    user_id: Optional[str] = Query(None)
):
    """
    Sends STOP_TRADING command via Redis (Unified Endpoint).
    Accepts user_id from either JSON request body or query parameter.
    """
    target_user_id = (data.user_id if data and data.user_id else None) or user_id
    if not target_user_id:
        raise HTTPException(
            status_code=422,
            detail="user_id is required either in request body or query parameter"
        )
    try:
        r = redis.from_url(REDIS_URL, decode_responses=True)
        command = {
            "action": "STOP_TRADING",
            "user_id": target_user_id,
            "data": {}
        }
        await r.publish("trading:commands", json.dumps(command))
        await r.close()
        return {"status": "success", "message": f"Stop command sent for {target_user_id}"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# --- Lifecycle Management ---

@app.on_event("startup")
async def startup_event():
    print("🚀 Starting Algo Execution Service Components...")
    
    # 1. Connect to MongoDB
    await connect_to_mongo()

    # 2. Connect to Redis
    await redis_manager.connect()

    # 3. Start Background Command Listener
    print("🎧 Starting background 'trading:commands' listener...")
    asyncio.create_task(redis_manager.subscribe("trading:commands", trading_manager.handle_command))

@app.on_event("shutdown")
async def shutdown_event():
    print("\n🛑 Shutting down gracefully...")
    
    # Stop all active users
    user_ids = list(trading_manager.active_traders.keys())
    for user_id in user_ids:
        await trading_manager.stop_user_trading(user_id)
        
    await redis_manager.disconnect()
    await close_mongo_connection()
    print("👋 Goodbye!")

if __name__ == "__main__":
    import uvicorn
    # Local execution (Render uses 'uvicorn app.main:app')
    uvicorn.run(app, host="0.0.0.0", port=8000)

# --- OLD NON-HTTP ENTRY POINT (KEEP FOR REFERENCE) ---
# async def main():
#     print("🚀 Starting Algo Execution Service...")
#     
#     # 1. Connect to MongoDB
#     try:
#         await connect_to_mongo()
#     except Exception as e:
#         print(f"❌ Failed to connect to DB: {e}")
#         return
#
#     # 2. Connect to Redis
#     try:
#         await redis_manager.connect()
#     except Exception as e:
#         print(f"❌ Failed to connect to Redis: {e}")
#         return
#
#     # 3. Subscribe to Commands
#     print("🎧 Waiting for commands on 'trading:commands'...")
#     try:
#         await redis_manager.subscribe("trading:commands", trading_manager.handle_command)
#         
#     except asyncio.CancelledError:
#         print("\n🛑 Caught cancellation, initiating shutdown...")
#     except Exception as e:
#         print(f"❌ Error in main loop: {e}")
#     finally:
#         print("\n🛑 Shutting down gracefully...")
#         print("Stopping all active trading sessions...")
#         user_ids = list(trading_manager.active_traders.keys())
#         for user_id in user_ids:
#             await trading_manager.stop_user_trading(user_id)
#             
#         await redis_manager.disconnect()
#         await close_mongo_connection()
#         print("👋 Goodbye!")
#
# if __name__ == "__main__":
#     try:
#         asyncio.run(main())
#     except KeyboardInterrupt:
#         pass

