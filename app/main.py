import asyncio
import os
import json
import redis.asyncio as redis
from typing import Any, Literal, Optional
from fastapi import Depends, FastAPI, HTTPException, Query
from app.security import require_gateway, validate_api_token
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from app.database import connect_to_mongo, close_mongo_connection
from app.services.redis_manager import redis_manager
from app.services.trading_manager import trading_manager
from app.analyzer.config import Config, DEFAULT_CONFIG

# Load environment variables
load_dotenv()

# Initialize FastAPI
app = FastAPI(title="Algo Execution Service", description="Unified Trading & Control Service",
              dependencies=[Depends(require_gateway)], docs_url=None, redoc_url=None, openapi_url=None)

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
    target_symbol: Literal["NSE_INDEX|Nifty Bank", "NSE_INDEX|Nifty 50"] = "NSE_INDEX|Nifty Bank"
    lots: int = Field(default=1, ge=1)
    risk_per_trade: float = Field(default=0.02, gt=0, le=0.02)
    max_daily_loss: float = Field(default=0.05, gt=0, le=0.05)
    sl_cooldown_minutes: int = Field(default=5, ge=0)
    direction_flip_cooldown_minutes: float = Field(default=2.0, ge=0)
    post_exit_cooldown_minutes: float = Field(default=2.0, ge=0)
    ENABLE_DYNAMIC_COOLDOWN: bool = False
    ENABLE_DEPTH_GATING: bool = True
    REQUIRE_DEPTH_TO_ENTER: bool = False
    MIN_DEPTH_QTY: int = Field(default=30, ge=1)
    MAX_SPREAD_WIDTH: float = Field(default=5.0, gt=0)
    ENABLE_OFI_DEPTH_GATING: bool = True
    MAX_DEPTH_IMBALANCE_RATIO: float = Field(default=3.0, gt=0)
    ENABLE_L2_DUAL_GUARD: bool = False
    MAX_L2_SPREAD: float = Field(default=3.5, gt=0)
    MIN_L2_BID_IMBALANCE: float = Field(default=0.15, ge=-1, le=1)
    WATCHDOG_INTERVAL_SEC: int = Field(default=60, ge=5)
    TICK_GAP_THRESHOLD_SEC: float = Field(default=120.0, gt=0)
    EVAL_GAP_THRESHOLD_SEC: float = Field(default=180.0, gt=0)
    RECORDER_BUFFER_SIZE: int = Field(default=50000, ge=1000)
    RECORDER_FLUSH_INTERVAL_SEC: float = Field(default=0.5, gt=0)
    RECORDER_FLUSH_BATCH_SIZE: int = Field(default=1000, ge=1)
    RECORDER_MIN_DISK_FREE_GB: float = Field(default=2.0, ge=0)
    RECORDER_MAX_RECOVERY_ATTEMPTS: int = Field(default=3, ge=0)

class StopTradingRequest(BaseModel):
    user_id: Optional[str] = None
    access_token: Optional[str] = None

# --- HTTP Endpoints ---
@app.get("/health")
async def health():
    return {"status": "ok", "paper_only": True}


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
                    **DEFAULT_CONFIG,
                    "trade_mode": data.trade_mode,
                    "capital": data.capital,
                    "PAPER_TRADING": data.trade_mode in ["PAPER", "VIRTUAL"],
                    "DEBUG_MODE": data.DEBUG_MODE,
                    "USE_AI_VALIDATION": data.USE_AI_VALIDATION,
                    "target_symbol": data.target_symbol,
                    "lots": data.lots,
                    "risk_per_trade": data.risk_per_trade,
                    "max_daily_loss": data.max_daily_loss,
                    "sl_cooldown_minutes": data.sl_cooldown_minutes,
                    "direction_flip_cooldown_minutes": data.direction_flip_cooldown_minutes,
                    "post_exit_cooldown_minutes": data.post_exit_cooldown_minutes,
                    "ENABLE_DYNAMIC_COOLDOWN": data.ENABLE_DYNAMIC_COOLDOWN,
                    "ENABLE_DEPTH_GATING": data.ENABLE_DEPTH_GATING,
                    "REQUIRE_DEPTH_TO_ENTER": data.REQUIRE_DEPTH_TO_ENTER,
                    "MIN_DEPTH_QTY": data.MIN_DEPTH_QTY,
                    "MAX_SPREAD_WIDTH": data.MAX_SPREAD_WIDTH,
                    "ENABLE_OFI_DEPTH_GATING": data.ENABLE_OFI_DEPTH_GATING,
                    "MAX_DEPTH_IMBALANCE_RATIO": data.MAX_DEPTH_IMBALANCE_RATIO,
                    "ENABLE_L2_DUAL_GUARD": data.ENABLE_L2_DUAL_GUARD,
                    "MAX_L2_SPREAD": data.MAX_L2_SPREAD,
                    "MIN_L2_BID_IMBALANCE": data.MIN_L2_BID_IMBALANCE,
                    "WATCHDOG_INTERVAL_SEC": data.WATCHDOG_INTERVAL_SEC,
                    "TICK_GAP_THRESHOLD_SEC": data.TICK_GAP_THRESHOLD_SEC,
                    "EVAL_GAP_THRESHOLD_SEC": data.EVAL_GAP_THRESHOLD_SEC,
                    "ENABLE_MARKET_DATA_RECORDER": data.ENABLE_MARKET_DATA_RECORDER,
                    "USE_DUCKDB_PARQUET_RECORDER": True,
                    "RECORDER_FORMAT": "parquet",
                    "RECORDER_SINK_REDIS_STREAM": False,
                    "REDIS_STREAM_KEY": "stream:market_data",
                    "RECORDER_OUTPUT_PATH": data.RECORDER_OUTPUT_PATH,
                    "RECORDER_BUFFER_SIZE": data.RECORDER_BUFFER_SIZE,
                    "RECORDER_FLUSH_INTERVAL_SEC": data.RECORDER_FLUSH_INTERVAL_SEC,
                    "RECORDER_FLUSH_BATCH_SIZE": data.RECORDER_FLUSH_BATCH_SIZE,
                    "RECORDER_MIN_DISK_FREE_GB": data.RECORDER_MIN_DISK_FREE_GB,
                    "RECORDER_MAX_RECOVERY_ATTEMPTS": data.RECORDER_MAX_RECOVERY_ATTEMPTS,
                }
            }
        }
        await r.publish("trading:commands", json.dumps(command))
        await r.close()
        return {"status": "success", "message": f"Start command sent for {data.user_id}"}
    except Exception as e:
        raise HTTPException(status_code=503, detail="Unable to send trading command")


@app.get("/control-panel/config")
async def control_panel_config() -> dict[str, Any]:
    """Describe dashboard-supported controls from the runtime defaults."""
    return {
        "strategy_version": Config.STRATEGY_VERSION,
        "paper_only": True,
        "risk_engine": {
            "enabled": True,
            "can_disable": False,
            "max_risk_per_trade": 0.02,
            "max_daily_loss": 0.05,
        },
        "defaults": StartTradingRequest(user_id="preview", access_token="preview").model_dump(
            exclude={"user_id", "access_token"}
        ),
        "strategy": {
            "editable": False,
            "min_score": Config.MIN_SCORE,
            "no_new_entry_after": "15:15",
            "force_exit_all_at": "15:20",
            "eod_audit_at": "15:30",
            "feature_flags": DEFAULT_CONFIG,
        },
    }


@app.get("/trading-status/{user_id}")
async def trading_status(user_id: str) -> dict[str, Any]:
    """Return a read-only snapshot used by the control panel."""
    trader = trading_manager.active_traders.get(user_id)
    if trader is None:
        return {
            "user_id": user_id,
            "active": False,
            "strategy_version": Config.STRATEGY_VERSION,
            "paper_only": True,
        }

    risk = await trader.risk_engine.get_stats()
    identity = trader._session_identity()
    active_trade = getattr(trader, "active_trade", None)
    trade = getattr(active_trade, "trade", None)
    market_snapshot = None
    if trader.is_active:
        state = trader.analyzer._get_state(trader.target_symbol)
        candle = state.candles[-1] if getattr(state, "candles", None) else None
        indicators = dict(getattr(state, "last_indicators", {}) or {})
        if candle or indicators:
            bias = indicators.get("tf15_trend") or indicators.get("dow_bias") or "NEUTRAL"
            market_snapshot = {"candle": candle, "vwap": indicators.get("vwap"), "trend": indicators.get("tf15_trend"), "regime": indicators.get("regime"), "bias": bias, "timestamp": indicators.get("timestamp")}
    return {
        "user_id": user_id,
        "active": bool(trader.is_active),
        "strategy_version": identity["strategy_version"],
        "session_id": identity["session_id"],
        "mode": "PAPER" if trader.config.get("PAPER_TRADING", True) else "LIVE",
        "paper_only": True,
        "target_symbol": trader.target_symbol,
        "risk": risk,
        "telemetry": {
            "ticks": trader.ticks_count,
            "candles": trader.candles_count,
            "evaluations": trader.evaluations_count,
            "last_tick": trader.last_tick_time.isoformat() if trader.last_tick_time else None,
            "last_evaluation": trader.last_evaluation_time.isoformat() if trader.last_evaluation_time else None,
        },
        "active_trade": {
            "id": str(getattr(trade, "id", "")),
            "symbol": getattr(trade, "symbol", None),
            "status": str(getattr(trade, "status", "")),
        } if trade is not None else None,
        "recorder": {
            "enabled": bool(getattr(trader.recorder, "is_enabled", False)),
            "output_path": trader.config.get("RECORDER_OUTPUT_PATH", "data/market_data"),
        },
        "market_snapshot": market_snapshot,
    }

@app.get("/market-snapshot/{user_id}")
async def market_snapshot(user_id: str) -> dict[str, Any]:
    """Return sanitized latest OHLC plus analyzer context; read-only."""
    trader = trading_manager.active_traders.get(user_id)
    if trader is None:
        return {"user_id": user_id, "available": False, "source": "upstox_v3"}
    key = trader.target_symbol
    service = getattr(trader, "market_data_service", None)
    quote = await service.fetch_quote_ohlc_v3(key, "1d") if service else None
    state = trader.analyzer._get_state(key)
    indicators = dict(getattr(state, "last_indicators", {}) or {})
    candle = state.candles[-1] if getattr(state, "candles", None) else None
    return {"user_id": user_id, "available": bool(quote or candle), "source": "upstox_v3" if quote else "analyzer_candle", "quote": quote, "candle": candle, "vwap": indicators.get("vwap"), "trend": indicators.get("tf15_trend"), "regime": indicators.get("regime"), "bias": indicators.get("tf15_trend") or indicators.get("dow_bias"), "timestamp": indicators.get("timestamp")}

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
        raise HTTPException(status_code=503, detail="Unable to send trading command")

# --- Lifecycle Management ---

@app.on_event("startup")
async def startup_event():
    validate_api_token()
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
    uvicorn.run(app, host="127.0.0.1", port=8000)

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
