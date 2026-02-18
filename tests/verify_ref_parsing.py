import json
import asyncio
from datetime import datetime
from typing import List, Dict, Optional, Tuple

# Mocking the parts of MarketDataService we want to test
class MockMarketDataService:
    def __init__(self):
        self.discovered_keys = {}
        self.base_url = "https://api.upstox.com/v2"
        self.headers = {}

    def normalize_instrument_key(self, key: str) -> str:
        if not key: return ""
        return key.replace(':', '|')

    def parse_contracts(self, raw_data: List[Dict]) -> List[str]:
        if raw_data and isinstance(raw_data[0], dict):
            return sorted(list(set(item['expiry'] for item in raw_data if 'expiry' in item)))
        return raw_data

    def extract_target_strikes(self, option_chain: Dict, spot_price: float, step: int = 100) -> Tuple[List[str], Dict]:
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

async def run_verification():
    print("--- Verification Started ---")
    
    # 1. Test Contract Parsing
    print("\n[1] Testing Contract Parsing...")
    with open('ref/option_contract.json', 'r') as f:
        contract_data = json.load(f)
    
    service = MockMarketDataService()
    expiries = service.parse_contracts(contract_data['data'])
    print(f"Unique Expiries found: {expiries}")
    assert "2026-02-24" in expiries
    print("[PASS] Contract Parsing Successful")

    # 2. Test Option Chain Processing
    print("\n[2] Testing Option Chain Processing...")
    with open('ref/option_chain.json', 'r') as f:
        chain_data = json.load(f)
    
    # Use a spot price from the data (underlying_spot_price: 61174.0)
    spot_price = 61174.0
    keys, metadata = service.extract_target_strikes(chain_data, spot_price, step=100)
    
    print(f"Subscription keys: {keys}")
    print(f"PCR: {metadata['pcr']:.4f}")
    print(f"Total Call OI: {metadata['total_call_oi']}")
    print(f"Total Put OI: {metadata['total_put_oi']}")
    
    # Expected ATM is 61200
    assert any("61200" in k for k in metadata['strikes'].keys())
    print("[PASS] Option Chain Processing Successful")

    print("\n--- All Verifications Passed! ---")

if __name__ == "__main__":
    asyncio.run(run_verification())
