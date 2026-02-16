import asyncio
import json
import ssl
import threading
import websocket
import upstox_client
from upstox_client.rest import ApiException

# ----------------------------------------------------------------------
# WebSocket V3 Session Patch: Fixes the 403 Forbidden Handshake
# ----------------------------------------------------------------------
class AuthorizedMarketDataFeederV3(upstox_client.feeder.market_data_feeder_v3.MarketDataFeederV3):
    """
    Overrides the SDK feeder to allow connecting to a dynamic authorized URI
    instead of the hardcoded legacy v3 endpoint.
    """
    def __init__(self, api_client=None, instrumentKeys=[], mode="full", 
                 on_open=None, on_message=None, on_error=None, on_close=None, 
                 authorized_url=None):
        super().__init__(api_client, instrumentKeys, mode, on_open, on_message, on_error, on_close)
        self.authorized_url = authorized_url

    def connect(self):
        if self.ws and self.ws.sock:
            return

        sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
        
        # USE THE DYNAMIC AUTHORIZED URL if provided
        ws_url = self.authorized_url or "wss://api.upstox.com/v3/feed/market-data-feed"
        
        # If we have an authorized URL (V3), Upstox usually RJECTS the Authorization header
        # because the 'code' in the URL already authorizes the session.
        if self.authorized_url:
            headers = {}
            print(f"[DEBUG] V3 Authorized Flow: Skipping Authorization header.")
        else:
            headers = {'Authorization': self.api_client.configuration.auth_settings().get("OAUTH2")["value"]}
        
        print(f"[DEBUG] Connecting to authorized WebSocket: {ws_url[:80]}...")
        
        self.ws = websocket.WebSocketApp(ws_url,
                                         header=headers,
                                         on_open=self.on_open,
                                         on_message=self.on_message,
                                         on_error=self.on_error,
                                         on_close=self.on_close)

        threading.Thread(target=self.ws.run_forever,
                         kwargs={"sslopt": sslopt}).start()

class AuthorizedMarketDataStreamerV3(upstox_client.MarketDataStreamerV3):
    """
    Overrides the SDK streamer to inject our AuthorizedMarketDataFeederV3.
    """
    def __init__(self, api_client=None, instrumentKeys=[], mode="ltpc", authorized_url=None):
        super().__init__(api_client, instrumentKeys, mode)
        self.authorized_url = authorized_url

    def connect(self):
        # We override connect to use our CUSTOM feeder class
        self.feeder = AuthorizedMarketDataFeederV3(
            api_client=self.api_client, 
            instrumentKeys=self.instrumentKeys, 
            mode=self.mode, 
            on_open=self.handle_open, 
            on_message=self.handle_message, 
            on_error=self.handle_error, 
            on_close=self.handle_close,
            authorized_url=self.authorized_url
        )
        self.feeder.connect()


class UpstoxWebSocket:
    def __init__(self, access_token: str, user_id: str = None, config: dict = None, on_data_callback=None):
        self.access_token = access_token.strip() if access_token else ""
        if self.access_token.startswith("Bearer "):
            self.access_token = self.access_token.replace("Bearer ", "").strip()
        self.user_id = user_id
        self.config = config or {}
        self.on_data_callback = on_data_callback

        if self.access_token:
             print(f"[DEBUG] UpstoxWebSocket initialized for {user_id}. Token len={len(self.access_token)}")
        else:
             print(f"[ERROR] UpstoxWebSocket: Token for {user_id} is EMPTY!")

        self.symbols = self.config.get("symbols", [
            "NSE_INDEX|Nifty Bank",
            "NSE_INDEX|Nifty 50",
        ])

        self.streamer = None
        self._initialized = False

    # ----------------------------------------------------------------------
    # Callback: Handle incoming market data
    # ----------------------------------------------------------------------
    def on_message(self, message):
        """Called when market data is received"""
        try:
            # The SDK automatically decodes protobuf messages
            # message is already a Python dict
            feeds = message.get("feeds", {})
            
            if not feeds:
                return

            # If a callback is registered, pass the data asynchronously
            if self.on_data_callback:
                # We need to ensure this is run in the event loop
                try:
                    loop = asyncio.get_event_loop()
                    if loop.is_running():
                        loop.create_task(self.on_data_callback(message))
                except RuntimeError:
                    # Fallback if no loop (should not happen in async app)
                    pass
            else:
                # Default logging if no callback
                print(f"📈 Tick Data: {len(feeds)} instruments updated")
                
        except Exception as e:
            print(f"❌ Error processing message: {e}")

    def on_open(self):
        """Called when WebSocket connection opens"""
        print(f"✅ WebSocket Connected for {self.user_id}")
        
        # Subscribe to initial instruments
        if self.symbols:
            self.subscribe(self.symbols)

    def on_error(self, error):
        """Called when an error occurs"""
        print(f"❌ WebSocket error: {error}")
        if "403" in str(error):
            print("[HINT] 403 Forbidden often happens after hours or with invalid subscription permissions." , error)

    def on_close(self, close_code, reason):
        """Called when WebSocket connection closes"""
        print(f"🔌 WebSocket closed (Code: {close_code}, Reason: {reason})")

    # ----------------------------------------------------------------------
    # Initialize streamer (replaces load_proto + get_market_feed_url)
    # ----------------------------------------------------------------------
    def _initialize_streamer(self):
        """Initialize the market data streamer with a manual Handshake Authorization"""
        if not self._initialized:
            print("🔌 Initializing Upstox Authorized V3 WebSocket…")
            
            # Create configuration
            configuration = upstox_client.Configuration()
            configuration.access_token = self.access_token
            api_client = upstox_client.ApiClient(configuration)
            
            # 1. FETCH AUTHORIZED REDIRECT URI (fixes 403 Forbidden)
            authorized_url = None
            try:
                print("[DEBUG] Requesting authorized WebSocket endpoint...")
                api_instance = upstox_client.WebsocketApi(api_client)
                auth_response = api_instance.get_market_data_feed_authorize_v3()
                
                if hasattr(auth_response, 'data') and hasattr(auth_response.data, 'authorized_redirect_uri'):
                    authorized_url = auth_response.data.authorized_redirect_uri
                    print(f"[OK] Authorized URI obtained: {authorized_url[:60]}...")
                else:
                    print(f"[WARN] Authorization response did not contain link. Falling back to SDK default.")
            except Exception as e:
                print(f"[ERROR] Failed to fetch WebSocket authorization: {e}. Handshake might fail with 403.")

            # 2. INITIALIZE CUSTOM STREAMER
            self.streamer = AuthorizedMarketDataStreamerV3(api_client, authorized_url=authorized_url)
            
            # Register event handlers
            self.streamer.on("open", self.on_open)
            self.streamer.on("message", self.on_message)
            self.streamer.on("error", self.on_error)
            self.streamer.on("close", self.on_close)
            
            self._initialized = True

    # ----------------------------------------------------------------------
    # Start WebSocket Connection (keeps same interface as before)
    # ----------------------------------------------------------------------
    async def start(self):
        """Initialize and start the market data streamer"""
        try:
            # Initialize streamer
            self._initialize_streamer()
            
            # Connect to WebSocket
            # Note: streamer.connect() is usually blocking or threaded in some SDKs.
            # Upstox V3 Python SDK streamer is threaded. 
            # We keep the main loop alive here.
            self.streamer.connect()
            
            # Keep the connection alive
            while True:
                await asyncio.sleep(1)
                
        except ApiException as e:
            print(f"❌ API Exception: {e}")
        except Exception as e:
            print(f"❌ Connection error: {e}")

    # ----------------------------------------------------------------------
    # Stop WebSocket Connection
    # ----------------------------------------------------------------------
    def stop(self):
        """Gracefully close the WebSocket connection"""
        if self.streamer:
            self.streamer.disconnect()
            print("🔌 WebSocket disconnected")

    # ----------------------------------------------------------------------
    # Change subscription (add/remove instruments)
    # ----------------------------------------------------------------------
    def subscribe(self, instruments: list, mode: str = "full"):
        """
        Subscribe to additional instruments.
        mode: "ltpc" (LTP+Close) or "full" (Depth, OHLC, Vol)
        """
        if self.streamer and instruments:
            try:
                self.streamer.subscribe(instruments, mode)
                print(f"📨 Subscribed to {len(instruments)} instruments")
            except Exception as e:
                print(f"❌ Subscribe Error: {e}")

    def unsubscribe(self, instruments: list):
        """Unsubscribe from instruments"""
        if self.streamer and instruments:
            try:
                self.streamer.unsubscribe(instruments)
                print(f"📭 Unsubscribed from {len(instruments)} instruments")
            except Exception as e:
                print(f"❌ Unsubscribe Error: {e}")


# ----------------------------------------------------------------------
# 🔥 EXAMPLE USAGE - Maintains backward compatibility
# ----------------------------------------------------------------------
# async def main():
#     # Your existing initialization pattern works unchanged:
#     access_token = ""
#     user_id = "user123"
#     config = {
#         "symbols": [
#             "NSE_INDEX|Nifty Bank",
#             "NSE_INDEX|Nifty 50",
#             "NSE_EQ|INE669E01016",
#         ]
#     }
    
    
#     ws_client = UpstoxWebSocket(access_token, user_id, config)
    
#     try:
#         # Start streaming (same as before)
#         await ws_client.start()
#     except KeyboardInterrupt:
#         print("\n⏹ Stopping...")
#         ws_client.stop()


# # Run the WebSocket client
# if __name__ == "__main__":
#     asyncio.run(main())