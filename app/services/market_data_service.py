import httpx
import asyncio
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
import json
import gzip
import io

class MarketDataService:
    def __init__(self, access_token: str):
        self.base_url = "https://api.upstox.com/v2"
        # Sanitize token
        self.access_token = access_token.strip() if access_token else ""
        if self.access_token.startswith("Bearer "):
            self.access_token = self.access_token.replace("Bearer ", "").strip()
        
        # Security-conscious debug logging
        if self.access_token:
            prefix = self.access_token[:5]
            suffix = self.access_token[-5:]
            print(f"[DEBUG] MarketDataService initialized with token: len={len(self.access_token)}, preview={prefix}...{suffix}")
        else:
            print("[ERROR] MarketDataService: Token is EMPTY!")

        self.headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.access_token}",
            "User-Agent": "python-upstox/1.0"
        }
        self.discovered_keys: Dict[str, str] = {} # requested_name -> actual_key

    async def discover_canonical_keys(self, symbols: List[str] = ["Nifty Bank", "Nifty 50"]):
        """
        Download the authoritative NSE instrument master and find correct keys.
        Caches the file locally for 7 days to avoid redundant heavy downloads.
        """
        import os
        import time
        
        file_path = "NSE.json.gz"
        cache_duration = 7 * 24 * 60 * 60  # 7 days in seconds
        
        # 1. Check if cache is valid
        if os.path.exists(file_path):
            file_age = time.time() - os.path.getmtime(file_path)
            if file_age < cache_duration:
                print(f"[INFO] Using cached instrument master (Age: {int(file_age/3600)}h)")
                with open(file_path, 'rb') as f:
                    content = gzip.decompress(f.read())
                    return self._process_master_data(json.loads(content), symbols)

        # 2. Download and save to cache
        url = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
        print(f"[INFO] Downloading fresh instrument master from {url}...")
        
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, timeout=30.0)
                if response.status_code == 200:
                    # 2b. Explicitly delete old file before saving new (as requested)
                    if os.path.exists(file_path):
                        os.remove(file_path)
                        
                    # Save to disk
                    with open(file_path, 'wb') as f:
                        f.write(response.content)
                    
                    content = gzip.decompress(response.content)
                    return self._process_master_data(json.loads(content), symbols)
                else:
                    print(f"[ERROR] Failed to download master: {response.status_code}")
            except Exception as e:
                print(f"[ERROR] Canonical discovery exception: {e}")
        return False

    def _process_master_data(self, data: List[Dict], symbols: List[str]) -> bool:
        """Helper to extract keys from master data JSON"""
        found_keys = {}
        for entry in data:
            if entry.get('segment') == 'NSE_INDEX':
                name = entry.get('name', '')
                trading_symbol = entry.get('trading_symbol', '')
                instr_key = entry.get('instrument_key', '')
                
                for s in symbols:
                    # Match name OR trading_symbol
                    if s.lower() == name.lower() or s.lower() in name.lower() or s.lower() == trading_symbol.lower():
                        found_keys[s] = instr_key
                        self.discovered_keys[f"NSE_INDEX|{s}"] = instr_key
                        self.discovered_keys[instr_key] = instr_key
                        print(f"[DEBUG] Canonical mapping: {s} -> {instr_key} (Name: {name}, Symbol: {trading_symbol})")
        
        if found_keys:
            print(f"[OK] Canonical discovery complete: {found_keys}")
            return True
        return False

    @staticmethod
    def normalize_instrument_key(key: str) -> str:
        """Ensure key format is standard for Upstox requests (usually uses pipe '|')"""
        if not key: return ""
        return key.replace(':', '|') 

    async def fetch_expiry_dates(self, instrument_key: str) -> List[str]:
        """
        Fetch available expiry dates for an instrument using the /v2/option/contract API.
        """
        # Ensure pipe for V2 API
        actual_key = self.normalize_instrument_key(self.discovered_keys.get(instrument_key, instrument_key))
        url = f"{self.base_url}/option/contract"
        params = {"instrument_key": actual_key}

        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, params=params, headers=self.headers)
                if response.status_code == 200:
                    data = response.json()
                    if data.get('status') == 'success' and 'data' in data:
                        raw_data = data['data']
                        
                        # Handle both List[str] and List[Dict] (based on ref/option_contract.json)
                        if raw_data and isinstance(raw_data[0], dict):
                            # Extract unique expiries from contract objects
                            expiries = sorted(list(set(item['expiry'] for item in raw_data if 'expiry' in item)))
                        else:
                            expiries = raw_data
                            
                        print(f"[OK] Fetched {len(expiries)} expiry dates for {actual_key}")
                        return expiries
                print(f"[ERROR] Failed to fetch contracts for {actual_key}: {response.text}")
            except Exception as e:
                print(f"[ERROR] Exception fetching option contracts: {e}")
        return []

    async def get_next_expiry(self, instrument_key: str) -> str:
        """Find the nearest expiry date using the official contracts API."""
        expiries = await self.fetch_expiry_dates(instrument_key)
        if expiries:
            # Assume they are sorted or find the closest to today
            today = datetime.now().strftime("%Y-%m-%d")
            valid_expiries = sorted([e for e in expiries if e >= today])
            if valid_expiries:
                print(f"[INFO] Next expiry for {instrument_key}: {valid_expiries[0]}")
                return valid_expiries[0]
        
        # Fallback to rule-based if API fails
        today = datetime.now()
        target_day = 2 if "Bank" in instrument_key else 3
        days_ahead = target_day - today.weekday()
        if days_ahead < 0: days_ahead += 7
        
        fallback = (today + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        print(f"[WARN] Contract discovery failed for {instrument_key}. Falling back to rule: {fallback}")
        return fallback

    async def fetch_option_chain(self, instrument_key: str, expiry_date: str) -> Dict:
        """Fetch option chain for a given instrument and expiry."""
        actual_key = self.discovered_keys.get(instrument_key, instrument_key)
        # FORCE PIPE for this specific v2 endpoint
        actual_key = actual_key.replace(':', '|')
        
        url = f"{self.base_url}/option/chain"
        print(f"[DEBUG] Option Chain URL: {url} , {actual_key} , {expiry_date} , {instrument_key}" )
        params = {"instrument_key": actual_key, "expiry_date": expiry_date}
        
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, params=params, headers=self.headers)
                if response.status_code == 200:
                    data = response.json()
                    if data.get('data'): 
                        print(f"[OK] Option Chain fetched for {actual_key} @ {expiry_date}: {len(data['data'])} strikes found.")
                        # Safeguard: showing first 2 entries only if they exist
                        preview = data['data'][:2]
                        print(f"[DEBUG] Option Chain Data Preview: {preview}")
                        return data
                    print(f"[DEBUG] Option Chain empty for {actual_key} @ {expiry_date}. Full Response: {data}")
                else:
                    print(f"[DEBUG] Option Chain API Error ({response.status_code}) for {actual_key} @ {expiry_date}: {response.text}")

            except Exception as e:
                print(f"❌ Exception fetching option chain: {e}")
                # Log detailed failure for tracing
                print(f"[DEBUG] Chain fetch attempt: Instrument={actual_key}, Expiry={expiry_date}")
        
        return {}

        return subscription_keys, strike_metadata

    def extract_target_strikes(self, option_chain: Dict, spot_price: float, step: int = 100, smart_selection: bool = True) -> Tuple[List[str], Dict]:
        """
        Identify target strikes and return instrument_keys and metadata.
        Ensures ATM strike is ALWAYS included regardless of quality filters.
        """
        if not option_chain or 'data' not in option_chain or not option_chain['data']:
            print("[WARN] extract_target_strikes: Option chain data is empty.")
            return [], {}

        chain_data = option_chain['data']
        calls = {}
        puts = {}
        
        # Internal helper for quality filtering
        def is_quality_strike(opt):
            if not opt or 'market_data' not in opt or 'option_greeks' not in opt:
                return False
            
            # 1. Bid-Ask Spread Filter (< 1.5%)
            md = opt['market_data']
            ltp = md.get('ltp', 0)
            if ltp > 0:
                spread = (md.get('ask_price', 0) - md.get('bid_price', 0)) / ltp
                if spread > 0.015: return False
                
            # 2. POP Filter (> 40%)
            pop = opt['option_greeks'].get('pop', 0)
            if pop > 0:
                if pop <= 1.0:
                    pop *= 100
                if pop < 40:
                    return False
                
            return True

        for entry in chain_data:
            strike_price = entry['strike_price']
            if entry['call_options']:
                calls[strike_price] = entry['call_options']
            if entry['put_options']:
                puts[strike_price] = entry['put_options']

        # Determine ATM Strike (The absolute fallback)
        atm_strike = round(spot_price / step) * step
        
        subscription_keys = []
        strike_metadata = {"pcr": 0.0, "strikes": {}}
        
        # Determine Target strikes via Smart Selection
        target_ce_strike = None
        target_pe_strike = None
        
        if smart_selection:
            min_ce_delta_diff = 1.0
            min_pe_delta_diff = 1.0
            
            for strike, opt in calls.items():
                if is_quality_strike(opt):
                    delta = opt['option_greeks'].get('delta')
                    if delta is not None and delta != 0:
                        if abs(delta - 0.5) < min_ce_delta_diff:
                            min_ce_delta_diff = abs(delta - 0.5)
                            target_ce_strike = strike
            
            for strike, opt in puts.items():
                if is_quality_strike(opt):
                    delta = opt['option_greeks'].get('delta')
                    if delta is not None and delta != 0:
                        if abs(abs(delta) - 0.5) < min_pe_delta_diff:
                            min_pe_delta_diff = abs(abs(delta) - 0.5)
                            target_pe_strike = strike

        # Map to track added strikes to avoid duplicates
        added_keys = set()
        
        # PCR Calculation (Global for the chain)
        total_call_oi = sum(opt['market_data'].get('oi', 0) for opt in calls.values())
        total_put_oi = sum(opt['market_data'].get('oi', 0) for opt in puts.values())
        strike_metadata['pcr'] = total_put_oi / total_call_oi if total_call_oi > 0 else 0
        strike_metadata['total_call_oi'] = total_call_oi
        strike_metadata['total_put_oi'] = total_put_oi

        # Helper to add strike to result
        def add_opt(strike, opt_type):
            data_map = calls if opt_type == "CE" else puts
            if strike in data_map:
                opt = data_map[strike]
                key = opt['instrument_key']
                if key not in added_keys:
                    subscription_keys.append(key)
                    added_keys.add(key)
                
                strike_metadata['strikes'][f"{strike}_{opt_type}"] = {
                    "instrument_key": key,
                    "ltp": opt['market_data'].get('ltp', 0),
                    "oi": opt['market_data'].get('oi', 0),
                    "type": opt_type, 
                    "strike": strike,
                    **{field: opt['option_greeks'].get(field)
                       for field in ('delta', 'theta', 'gamma', 'vega', 'iv', 'rho', 'pop')}
                }

        # Priority 1: Smart Selected Strikes
        if smart_selection:
            if target_ce_strike: add_opt(target_ce_strike, "CE")
            if target_pe_strike: add_opt(target_pe_strike, "PE")
        
        # Priority 2: ATM Strike (CRITICAL FALLBACK)
        # Always ensure ATM CE and PE are in the map, even if not P1
        add_opt(atm_strike, "CE")
        add_opt(atm_strike, "PE")
        
        # Priority 3: Surround ATM with wider range (+/- 10 strikes)
        # This prevents "Strike NOT FOUND" during rapid market moves
        for i in range(1, 11):
            for strike in [atm_strike - (i * step), atm_strike + (i * step)]:
                add_opt(strike, "CE")
                add_opt(strike, "PE")

        print(f"[DEBUG] Extracted {len(strike_metadata['strikes'])} strikes. ATM: {atm_strike}")
        return subscription_keys, strike_metadata

    async def get_market_status(self, instrument_key: str = "NSE_INDEX|Nifty Bank") -> float:
        """Helper to get current index spot price and discover ACTUAL instrument keys."""
        # ENSURE PIPE for V2 LTP API
        actual_key = self.normalize_instrument_key(self.discovered_keys.get(instrument_key, instrument_key))
        
        url = f"{self.base_url}/market-quote/ltp"
        params = {"instrument_key": actual_key}
        
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, params=params, headers=self.headers)
                if response.status_code == 200:
                    data = response.json()
                    if 'data' in data and data['data']:
                        feed_data = data['data']
                        
                        # Direct Match
                        if actual_key in feed_data:
                            return feed_data[actual_key]['last_price']
                        
                        # Fuzzy Match (Fallback if canonical discovery wasn't called or failed)
                        def clean(s): return s.replace(':', '|').lower().strip()
                        target_clean = clean(instrument_key)
                        for key, details in feed_data.items():
                            if clean(key) == target_clean:
                                self.discovered_keys[instrument_key] = key
                                print(f"[INFO] Discovered actual key: '{key}' for requested '{instrument_key}'")
                                return details['last_price']
                print(f"[ERROR] Market Status Failed for {actual_key}: {response.text}")
            except Exception as e:
                print(f"[ERROR] Exception fetching market status: {e}")
        return 0.0

    async def fetch_quote_ohlc_v3(self, instrument_key: str, interval: str = "1d") -> Optional[Dict]:
        """Read-only current OHLC quote from Upstox V3."""
        if not self.access_token or not instrument_key:
            return None
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                response = await client.get(
                    "https://api.upstox.com/v3/market-quote/ohlc",
                    params={"instrument_key": instrument_key, "interval": interval},
                    headers=self.headers,
                )
                response.raise_for_status()
                payload = response.json()
                data = payload.get("data") or {}
                row = data.get(instrument_key) if isinstance(data, dict) else None
                if row is None and isinstance(data, dict):
                    normalized = instrument_key.replace("%7C", "|")
                    row = data.get(normalized)
                if row is None and isinstance(data, dict):
                    row = next(iter(data.values()), None)
                return row if isinstance(row, dict) else None
        except (httpx.HTTPError, ValueError, StopAsyncIteration):
            return None

    async def fetch_historical_data(self, instrument_key: str, interval: str = "1minute", days: int = 5) -> List[Dict]:
        """Fetch historical candles to warm up indicators."""
        actual_key = self.discovered_keys.get(instrument_key, instrument_key)
        
        # Calculate to_date and from_date
        to_date = datetime.now().strftime("%Y-%m-%d")
        from_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        
        url = f"https://api.upstox.com/v2/historical-candle/{actual_key}/{interval}/{to_date}/{from_date}"
        
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, headers={"Accept": "application/json"})
                if response.status_code == 200:
                    data = response.json()
                    if "data" in data and "candles" in data["data"]:
                        candles = []
                        for c in data["data"]["candles"]:
                            # ISO format from Upstox might be TZ-aware, strip it for consistency with live data
                            dt = datetime.fromisoformat(c[0])
                            if dt.tzinfo:
                                dt = dt.replace(tzinfo=None)
                                
                            candles.append({
                                'timestamp': dt,
                                'open': float(c[1]),
                                'high': float(c[2]),
                                'low': float(c[3]),
                                'close': float(c[4]),
                                'volume': float(c[5])
                            })
                        candles.sort(key=lambda x: x['timestamp'])
                        print(f"[INFO] Fetched {len(candles)} historical candles for {actual_key}")
                        return candles
                
                print(f"[WARN] Failed to fetch history for {actual_key}: {response.status_code}")
                return []
            except Exception as e:
                print(f"[ERROR] Exception fetching history: {e}")
                return []
