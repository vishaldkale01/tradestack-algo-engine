import asyncio
import os
import signal
from app.database import connect_to_mongo, close_mongo_connection
from app.services.redis_manager import redis_manager
from app.services.trading_manager import trading_manager
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

async def main():
    print("🚀 Starting Algo Execution Service...")
    
    # 1. Connect to MongoDB
    try:
        await connect_to_mongo()
    except Exception as e:
        print(f"❌ Failed to connect to DB: {e}")
        return

    # 2. Connect to Redis
    try:
        await redis_manager.connect()
    except Exception as e:
        print(f"❌ Failed to connect to Redis: {e}")
        return

    # 3. Subscribe to Commands
    print("🎧 Waiting for commands on 'trading:commands'...")
    try:
        await redis_manager.subscribe("trading:commands", trading_manager.handle_command)
        
    except asyncio.CancelledError:
        print("\n🛑 Caught cancellation, initiating shutdown...")
    except Exception as e:
        print(f"❌ Error in main loop: {e}")
    finally:
        print("\n🛑 Shutting down gracefully...")
        print("Stopping all active trading sessions...")
        # Gracefully stop all active users within the SAME event loop
        user_ids = list(trading_manager.active_traders.keys())
        for user_id in user_ids:
            await trading_manager.stop_user_trading(user_id)
            
        await redis_manager.disconnect()
        await close_mongo_connection()
        print("👋 Goodbye!")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # Expected exit path on Windows Ctrl+C / Terminal close
        pass

