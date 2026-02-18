import asyncio
import threading
from unittest.mock import MagicMock
import sys
import os

# Add project root to sys.path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.services.websocket_client import UpstoxWebSocket

# Patch UpstoxWebSocket to avoid real connection in test
class TestWS(UpstoxWebSocket):
    async def start(self):
        self.loop = asyncio.get_running_loop()
        print(f"[TEST] Loop captured: {self.loop}")

async def run_test():
    ws = TestWS("token", "user1", {})
    
    # Real app uses async def on_market_data(self, message)
    async def mock_on_data(message):
        print(f"[TEST] Received message in event loop: {message}")
        # Validate thread
        print(f"[TEST] Callback running in thread: {threading.current_thread().name}")

    ws.on_data_callback = mock_on_data
    
    # Initialize the loop capture
    await ws.start()
    
    print(f"[TEST] Main thread: {threading.current_thread().name}")
    
    # Simulate message from background thread
    def background_thread_func():
        print(f"[TEST] Background thread: {threading.current_thread().name}")
        # This calls call_soon_threadsafe
        ws.on_message({"feeds": {"NSE_INDEX:Nifty Bank": {"ff": {"ltpc": {"ltp": 61255.35}}}}})
    
    t = threading.Thread(target=background_thread_func, name="FeederThread")
    t.start()
    t.join()
    
    # Wait for the task to be processed in the main loop
    await asyncio.sleep(0.5)
    print("[TEST] Test complete.")

if __name__ == "__main__":
    asyncio.run(run_test())
