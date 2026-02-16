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
                instr_key = entry.get('instrument_key', '')
                
                for s in symbols:
                    if s.lower() == name.lower() or s.lower() in name.lower():
                        found_keys[s] = instr_key
                        self.discovered_keys[f"NSE_INDEX|{s}"] = instr_key
                        self.discovered_keys[instr_key] = instr_key
        
        if found_keys:
            print(f"[OK] Canonical discovery complete: {found_keys}")
            return True
        return False

    @staticmethod
    def normalize_instrument_key(key: str) -> str:
        """Ensure key format is standard for Upstox requests (usually uses pipe '|')"""
        if not key: return ""
        return key.replace(':', '|') 

    async def _search_valid_key_and_expiry(self, requested_key: str) -> Tuple[Optional[str], Optional[str]]:
        """
        Deep search for a valid instrument key and current expiry.
        Ensures the discovered key uses the pipe '|' separator preferred by v2 APIs.
        """
        # Formats to try (always force Pipe here as it's for Option Chain)
        base_clean = requested_key.replace(':', '|')
        candidates = [base_clean]
        
        core_name = base_clean.split('|')[-1]
        candidates.extend([
            f"NSE_INDEX|{core_name.upper()}",
            f"NSE_INDEX|{core_name.replace(' ', '_')}",
            f"NSE_INDEX|{core_name.replace('_', ' ')}"
        ])
        
        # De-duplicate
        candidates = list(dict.fromkeys(candidates))
        
        async with httpx.AsyncClient() as client:
            for fmt in candidates:
                url = f"{self.base_url}/option/chain"
                
                # Try common expiry dates
                today = datetime.now()
                potential_dates = []
                for days in range(14): 
                    target = today + timedelta(days=days)
                    if target.weekday() in [2, 3]: # Wed or Thu
                        potential_dates.append(target.strftime("%Y-%m-%d"))

                for exp in potential_dates:
                    params = {"instrument_key": fmt, "expiry_date": exp}
                    try:
                        response = await client.get(url, params=params, headers=self.headers)
                        if response.status_code == 200:
                            data = response.json()
                            if data.get('data'):
                                print(f"[INFO] Validated working key for Option Chain: {fmt} @ {exp}")
                                self.discovered_keys[requested_key] = fmt
                                return fmt, exp
                        elif response.status_code == 403:
                            print(f"[DEBUG] Search loop hit 403 Forbidden for {fmt} @ {exp}. Handshake/Auth rejected.")
                    except Exception as e:
                        continue
        return None, None

    async def get_next_expiry(self, instrument_key: str) -> str:
        """Find the nearest expiry date."""
        fmt, exp = await self._search_valid_key_and_expiry(instrument_key)
        if exp: return exp
        
        today = datetime.now()
        target_day = 2 if "Bank" in instrument_key else 3
        days_ahead = target_day - today.weekday()
        if days_ahead < 0: days_ahead += 7
        
        fallback = (today + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        print(f"[WARN] Key validation failed for {instrument_key}. Falling back to rule: {fallback}")
        return fallback

    async def fetch_option_chain(self, instrument_key: str, expiry_date: str) -> Dict:
        """Fetch option chain for a given instrument and expiry."""
        actual_key = self.discovered_keys.get(instrument_key, instrument_key)
        # FORCE PIPE for this specific v2 endpoint
        actual_key = actual_key.replace(':', '|')
        
        url = f"{self.base_url}/option/chain"
        params = {"instrument_key": actual_key, "expiry_date": expiry_date}
        
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(url, params=params, headers=self.headers)
                if response.status_code == 200:
                    data = response.json()
                    if data.get('data'): 
                        print(f"[OK] Option Chain fetched for {actual_key} @ {expiry_date}: {len(data['data'])} strikes found.")
                        print(f"[DEBUG] Option Chain Data: {data['data'][:2]}... (showing first 2 entries)")
                        return data
                    print(f"[DEBUG] Option Chain empty for {actual_key} @ {expiry_date}. Full Response: {data}")
                else:
                    print(f"[DEBUG] Option Chain API Error ({response.status_code}) for {actual_key} @ {expiry_date}: {response.text}")

            except Exception as e:
                print(f"❌ Exception fetching option chain: {e}")
        
        return {}

    def extract_target_strikes(self, option_chain: Dict, spot_price: float, step: int = 100) -> Tuple[List[str], Dict]:
        """Identify ATM, +1/-1 ITM/OTM strikes and return instrument_keys and metadata."""
        if not option_chain or 'data' not in option_chain or not option_chain['data']:
            return [], {}

        chain_data = option_chain['data']
        calls = {}
        puts = {}
        
        for entry in chain_data:
            strike_price = entry['strike_price']
            if entry['call_options']:
                calls[strike_price] = entry['call_options']
            if entry['put_options']:
                puts[strike_price] = entry['put_options']

        atm_strike = round(spot_price / step) * step
        target_strikes = [atm_strike - step, atm_strike, atm_strike + step]
        
        subscription_keys = []
        strike_metadata = {"pcr": 0.0, "strikes": {}}
        total_call_oi = 0
        total_put_oi = 0

        for strike in calls:
            total_call_oi += calls[strike]['market_data'].get('oi', 0)
            if strike in puts:
                total_put_oi += puts[strike]['market_data'].get('oi', 0)

        strike_metadata['pcr'] = total_put_oi / total_call_oi if total_call_oi > 0 else 0
        strike_metadata['total_call_oi'] = total_call_oi
        strike_metadata['total_put_oi'] = total_put_oi

        for strike in target_strikes:
            if strike in calls:
                ce_data = calls[strike]
                subscription_keys.append(ce_data['instrument_key'])
                strike_metadata['strikes'][f"{strike}_CE"] = {
                    "instrument_key": ce_data['instrument_key'],
                    "ltp": ce_data['market_data']['ltp'],
                    "oi": ce_data['market_data']['oi'],
                    "type": "CE", "strike": strike
                }
            if strike in puts:
                pe_data = puts[strike]
                subscription_keys.append(pe_data['instrument_key'])
                strike_metadata['strikes'][f"{strike}_PE"] = {
                    "instrument_key": pe_data['instrument_key'],
                    "ltp": pe_data['market_data']['ltp'],
                    "oi": pe_data['market_data']['oi'],
                    "type": "PE", "strike": strike
                }
        return subscription_keys, strike_metadata

    async def get_market_status(self, instrument_key: str = "NSE_INDEX|Nifty Bank") -> float:
        """Helper to get current index spot price and discover ACTUAL instrument keys."""
        actual_key = self.discovered_keys.get(instrument_key, instrument_key)
        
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
                            candles.append({
                                'timestamp': datetime.fromisoformat(c[0]),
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
