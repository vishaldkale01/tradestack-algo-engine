import sys
import os
from datetime import datetime

# Mocking parts of TradingManager logic to test LTP extraction
def extract_ltp_and_candle(instrument_key, feed):
    ltp = 0
    
    # Case A: Top-level LTPC
    if 'ltpc' in feed:
        ltp = feed['ltpc'].get('ltp', feed['ltpc'].get('cp', 0))
    
    # Case B: Inside FullFeed (handle both SDK aliases 'ff' and 'fullFeed')
    ff = feed.get('ff', feed.get('fullFeed', {}))
    inner_ff = {}
    if 'indexFF' in ff:
        inner_ff = ff['indexFF']
    elif 'marketFF' in ff:
        inner_ff = ff['marketFF']
    
    if not ltp and inner_ff:
        ltpc = inner_ff.get('ltpc', {})
        ltp = ltpc.get('ltp', ltpc.get('cp', 0))
    
    # Case C: Inside OptionChain (handle both 'oc' and 'optionChain')
    oc = feed.get('oc', feed.get('optionChain', {}))
    if not ltp and oc:
        ltpc = oc.get('ltpc', {})
        ltp = ltpc.get('ltp', ltpc.get('cp', 0))
    
    # Extract Candle
    candle = None
    target_ff = inner_ff if inner_ff else ff
    if 'marketOHLC' in target_ff:
        ohlc_data = target_ff['marketOHLC'].get('ohlc', [])
        if ohlc_data:
            for c in ohlc_data:
                 if c.get('interval') in ['I1', '1d']:
                      candle = {
                          'timestamp': datetime.fromtimestamp(int(c['ts']) / 1000),
                          'open': float(c['open']),
                          'high': float(c['high']),
                          'low': float(c['low']),
                          'close': float(c['close']),
                          'volume': float(c.get('volume', 0))
                      }
                      if c.get('interval') == 'I1': break
                      
    return ltp, candle

def test():
    test_cases = [
        {
            "name": "Top-level LTPC only",
            "feed": {"ltpc": {"ltp": 25000.5, "ltq": 10}},
            "expected_ltp": 25000.5
        },
        {
            "name": "Index Full Feed",
            "feed": {
                "ff": {
                    "indexFF": {
                        "ltpc": {"ltp": 48000.1, "cp": 47900},
                        "marketOHLC": {"ohlc": [{"interval": "I1", "ts": "1700000000000", "open": 48000, "high": 48010, "low": 47990, "close": 48005}]}
                    }
                }
            },
            "expected_ltp": 48000.1,
            "has_candle": True
        },
        {
            "name": "Market Full Feed (short alias)",
            "feed": {
                "ff": {
                    "marketFF": {
                        "ltpc": {"ltp": 750.2, "cp": 745},
                        "marketOHLC": {"ohlc": [{"interval": "I1", "ts": "1700000000000", "open": 750, "high": 751, "low": 749, "close": 750.5}]}
                    }
                }
            },
            "expected_ltp": 750.2,
            "has_candle": True
        },
        {
            "name": "Market Full Feed (descriptive alias)",
            "feed": {
                "fullFeed": {
                    "marketFF": {
                        "ltpc": {"ltp": 750.2, "cp": 745},
                        "marketOHLC": {"ohlc": [{"interval": "I1", "ts": "1700000000000", "open": 750, "high": 751, "low": 749, "close": 750.5}]}
                    }
                }
            },
            "expected_ltp": 750.2,
            "has_candle": True
        },
        {
            "name": "Option Chain LTP (short alias)",
            "feed": {
                "oc": {
                    "ltpc": {"ltp": 120.5, "cp": 115}
                }
            },
            "expected_ltp": 120.5
        },
        {
            "name": "Option Chain LTP (descriptive alias)",
            "feed": {
                "optionChain": {
                    "ltpc": {"ltp": 120.5, "cp": 115}
                }
            },
            "expected_ltp": 120.5
        },
        {
            "name": "Hybrid (LTPC and FF)",
            "feed": {
                "ltpc": {"ltp": 48000.5},
                "ff": {
                    "indexFF": {
                        "marketOHLC": {"ohlc": [{"interval": "I1", "ts": "1700000000000", "open": 48000, "high": 48010, "low": 47990, "close": 48005}]}
                    }
                }
            },
            "expected_ltp": 48000.5,
            "has_candle": True
        }
    ]

    for case in test_cases:
        ltp, candle = extract_ltp_and_candle("TEST_SYMBOL", case["feed"])
        print(f"Testing Case: {case['name']}")
        print(f"  Got LTP: {ltp}")
        assert ltp == case["expected_ltp"], f"LTP mismatch! Expected {case['expected_ltp']}, got {ltp}"
        
        if case.get("has_candle"):
            assert candle is not None, "Expected candle data but got None"
            print(f"  Captured Candle: {candle['open']} - {candle['close']}")
        
        print(f"  Result: PASS\n")

if __name__ == "__main__":
    try:
        test()
        print("All extraction tests PASSED!")
    except Exception as e:
        print(f"Test FAILED: {e}")
        sys.exit(1)
