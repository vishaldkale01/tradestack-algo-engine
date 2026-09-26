import asyncio
import json
import ssl
import threading
import websocket
import upstox_client
from upstox_client.rest import ApiException
from app.utils.logger import CustomLogger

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
        
        # Upstox V3 Market Data Feeder often requires BOTH the authorized 'code' in the URL 
        # AND the Authorization header for the handshake to succeed (avoids 401).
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
    def __init__(self, access_token: str, user_id: str = None, config: dict = None, on_data_callback=None, recorder=None):
        self.access_token = access_token.strip() if access_token else ""
        if self.access_token.startswith("Bearer "):
            self.access_token = self.access_token.replace("Bearer ", "").strip()
        self.user_id = user_id
        self.config = config or {}
        self.on_data_callback = on_data_callback
        self.recorder = recorder

        # Logging Setup
        self.logger = CustomLogger("WS", debug_enabled=self.config.get("DEBUG_MODE", False))

        if self.access_token:
             print(f"[DEBUG] UpstoxWebSocket initialized for {user_id}. Token len={len(self.access_token)}")
        else:
             print(f"[ERROR] UpstoxWebSocket: Token for {user_id} is EMPTY!")

        # Default to a single symbol (Bank Nifty) for optimized performance as requested.
        # Can be overridden via config['symbols'] (list) or config['target_symbol'] (string)
        self.symbols = self.config.get("symbols")
        if not self.symbols:
            target = self.config.get("target_symbol", "NSE_INDEX|Nifty Bank")
            self.symbols = [target]

        self.streamer = None
        self._initialized = False
        self.loop = None
        self.is_connected = False

        # Tracks ALL instruments ever subscribed so we can re-subscribe on reconnect
        self.all_symbols: set = set(self.symbols)
        # Optional: async callback fired after a successful reconnect
        # e.g.  ws.on_reconnect_callback = my_async_fn
        self.on_reconnect_callback = None

        # Reconnect settings
        self._reconnect_attempts = 0
        self._max_reconnect_attempts = self.config.get("max_reconnect_attempts", 10)
        self._reconnect_base_delay = self.config.get("reconnect_base_delay", 2)   # seconds
        self._reconnect_max_delay = self.config.get("reconnect_max_delay", 60)    # seconds
        self._reconnecting = False
        # Optional: token refresh callback — set this to a coroutine that returns a fresh token
        # e.g.  ws.get_fresh_token = my_async_fn
        self.get_fresh_token = None

    # ----------------------------------------------------------------------
    # Callback: Handle incoming market data
    # ----------------------------------------------------------------------
    def on_message(self, message):
        """Called when market data is received"""
        try:
            # Non-Blocking Async Sidecar Tap (Captures RAW payload before any processing)
            if self.recorder and self.recorder.is_enabled:
                self.recorder.enqueue(message)

            # The SDK automatically decodes protobuf messages
            # message is already a Python dict
            feeds = message.get("feeds", {})
            
            if not feeds:
                self.logger.debug(f"Received empty feed message: {message}")
                return
            
            # Robust Logging
            self.logger.debug(f"Raw Feed received ({len(feeds)} symbols)")

            # Default logging for pulse check
            if feeds:
                 first_key = list(feeds.keys())[0] if feeds else "N/A"
                 self.logger.debug(f"Tick Received for {len(feeds)} instruments (e.g. {first_key})")

            # If a callback is registered, pass the data asynchronously
            if self.on_data_callback and self.loop:
                if self.loop.is_running():
                    # Thread-safe dispatch to the main event loop
                    self.loop.call_soon_threadsafe(
                        lambda: asyncio.create_task(self.on_data_callback(message))
                    )
                else:
                    self.logger.debug("Skipping message: Event loop is not running.")
            elif not self.loop:
                print(f"[WARN] WebSocket received data but event loop is not captured!")
                
        except Exception as e:
            self.logger.exception("Error processing message")

    def on_open(self):
        """Called when WebSocket connection opens (initial connect OR after reconnect)"""
        was_reconnect = self._reconnect_attempts > 0
        if was_reconnect:
            self.logger.mandatory(f"[WS] ✅ Reconnected for {self.user_id}. Re-subscribing {len(self.all_symbols)} instruments.")
        else:
            self.logger.mandatory(f"[WS] ✅ Connected for {self.user_id}.")
        self.is_connected = True

        # Re-subscribe to ALL known instruments (initial + any added later)
        instruments_to_sub = list(self.all_symbols) if self.all_symbols else self.symbols
        if instruments_to_sub:
            self.subscribe(instruments_to_sub)

        # Fire reconnect callback so trading_manager can refresh option chain immediately
        if was_reconnect and self.on_reconnect_callback and self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self.on_reconnect_callback(), loop=self.loop)
            )

    def on_error(self, error):
        """Called when an error occurs"""
        self.logger.error(f"WebSocket error: {error}")
        if "403" in str(error):
            self.logger.mandatory("[HINT] 403 Forbidden often happens after hours or with invalid subscription permissions.")
        if "401" in str(error):
            self.logger.mandatory("[HINT] 401 Unauthorized — access token may have expired. Will attempt token refresh on reconnect.")

    def on_close(self, close_code, reason):
        """Called when WebSocket connection closes — triggers auto-reconnect with backoff"""
        self.logger.mandatory(f"WebSocket closed (Code: {close_code}, Reason: {reason})")

        # Mark connection as dead so subscribe() guards work correctly
        self.is_connected = False

        # Reset initialised flag so next connect() re-fetches a fresh authorized URL
        # (critical when a 401 was caused by an expired token / stale URL)
        self._initialized = False
        self.streamer = None

        # Schedule reconnect on the event loop (non-blocking)
        if self.loop and self.loop.is_running() and not self._reconnecting:
            self.loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self._reconnect(), loop=self.loop)
            )

    async def _reconnect(self):
        """Exponential-backoff reconnect loop. Runs on the main event loop."""
        if self._reconnecting:
            return
        self._reconnecting = True

        while self._reconnect_attempts < self._max_reconnect_attempts:
            self._reconnect_attempts += 1
            delay = min(
                self._reconnect_base_delay * (2 ** (self._reconnect_attempts - 1)),
                self._reconnect_max_delay
            )
            self.logger.mandatory(
                f"[WS] Reconnect attempt {self._reconnect_attempts}/{self._max_reconnect_attempts} "
                f"in {delay:.0f}s…"
            )
            await asyncio.sleep(delay)

            try:
                # Optionally refresh the access token before reconnecting
                if self.get_fresh_token is not None:
                    fresh = await self.get_fresh_token()
                    if fresh:
                        self.access_token = fresh.strip().replace("Bearer ", "")
                        self.logger.mandatory("[WS] Access token refreshed before reconnect.")

                self._initialize_streamer()   # fetches a new authorized_url
                self.streamer.connect()
                self.logger.mandatory(f"[WS] Reconnected successfully (attempt {self._reconnect_attempts}).")
                self._reconnect_attempts = 0  # reset on success
                break
            except Exception as e:
                self.logger.error(f"[WS] Reconnect attempt {self._reconnect_attempts} failed: {e}")
        else:
            self.logger.mandatory(
                f"[WS] Gave up after {self._max_reconnect_attempts} reconnect attempts. "
                f"Manual restart required."
            )

        self._reconnecting = False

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
                self.logger.exception("Failed to fetch WebSocket authorization. Handshake might fail with 403.")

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
            # Capture the current event loop for thread-safe callbacks later
            self.loop = asyncio.get_running_loop()
            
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
            self.logger.exception("Upstox API Exception")
        except Exception as e:
            self.logger.exception("WebSocket connection error")

    def update_token(self, new_token: str):
        """Call this externally when you have a fresh Upstox access token."""
        self.access_token = new_token.strip().replace("Bearer ", "")
        self.logger.mandatory("[WS] Access token updated externally.")

    # ----------------------------------------------------------------------
    # Stop WebSocket Connection
    # ----------------------------------------------------------------------
    def stop(self):
        """Gracefully close the WebSocket connection"""
        if self.streamer:
            self.streamer.disconnect()
            print(f"[WS] WebSocket disconnected")

    # ----------------------------------------------------------------------
    # Change subscription (add/remove instruments)
    # ----------------------------------------------------------------------
    def subscribe(self, instruments: list, mode: str = "full"):
        """
        Subscribe to additional instruments.
        mode: "ltpc" (LTP+Close) or "full" (Depth, OHLC, Vol)
        """
        if not self.streamer:
            self.logger.error("[WS] Cannot subscribe: Streamer not initialized.")
            return

        if not self.is_connected:
            self.logger.warning(f"[WS] Cannot subscribe yet: Connection is not active for {self.user_id}")
            return

        if instruments:
            # Track all instruments for re-subscription after reconnect
            self.all_symbols.update(instruments)
            try:
                self.streamer.subscribe(instruments, mode)
                self.logger.info(f"[WS] Subscribed to {len(instruments)} instruments: {instruments[:3]}...")
            except Exception as e:
                # Log without exception trace for "Not Open" as it's common during startup
                if "not open" in str(e).lower():
                    self.logger.warning(f"[WS] Subscription failed: WebSocket is not open for {self.user_id}")
                else:
                    self.logger.exception("WebSocket Subscribe Error")

    def unsubscribe(self, instruments: list):
        """Unsubscribe from instruments"""
        if self.streamer and instruments:
            try:
                self.streamer.unsubscribe(instruments)
                self.logger.info(f"[WS] Unsubscribed from {len(instruments)} instruments: {instruments}")
            except Exception as e:
                self.logger.exception("WebSocket Unsubscribe Error")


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