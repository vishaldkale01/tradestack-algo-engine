"""
Database configuration and connection management
"""
from motor.motor_asyncio import AsyncIOMotorClient
from app.config import settings
import os

# MongoDB client
_client = None
_database = None


async def connect_to_mongo():
    """Connect to MongoDB"""
    global _client, _database
    
    mongodb_uri = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
    database_name = os.getenv("DATABASE_NAME", "upstox_trading")
    
    try:
        _client = AsyncIOMotorClient(mongodb_uri, serverSelectionTimeoutMS=2000)
        _database = _client[database_name]
        
        # Test connection
        await _client.admin.command('ping')
        print(f"[OK] Connected to MongoDB: {database_name}")
        
    except Exception as e:
        print("[ERROR] Failed to connect to MongoDB")
        raise RuntimeError("MongoDB connection failed; check local configuration") from None


async def close_mongo_connection():
    """Close MongoDB connection"""
    global _client
    if _client:
        _client.close()
        print("MongoDB connection closed")


async def get_database():
    """Get database instance"""
    global _database

    # A unit test must never fall through from an expired mock/patch into the
    # configured live database. Tests that deliberately exercise an external
    # test database must opt in explicitly.
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("ALLOW_LIVE_DB_IN_TESTS") != "1":
        raise RuntimeError("Live database access is disabled while pytest is running")
    
    if _database is None:
        await connect_to_mongo()
    
    return _database
