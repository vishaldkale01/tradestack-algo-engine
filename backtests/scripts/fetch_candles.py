"""
Fetch Historical Candles from Upstox Public API
=================================================
Downloads 1-minute Bank Nifty candles for specific dates.
Saves to scratch/candles_YYYYMMDD.json in the same format
used by the multi-day validation framework.

Usage:
    python scratch/fetch_candles.py                    # Fetch all dates in DATES_TO_FETCH
    python scratch/fetch_candles.py 2026-06-12         # Fetch a single date
    python scratch/fetch_candles.py 2026-06-09 2026-06-10 2026-06-11  # Multiple dates

The Upstox historical candle API is PUBLIC (no auth token needed).
"""

import sys, os, json, asyncio
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

# ─────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

# Upstox instrument key for Bank Nifty index
INSTRUMENT_KEY = "NSE_INDEX|Nifty Bank"
INTERVAL = "1minute"

# Market hours for filtering (IST)
MARKET_OPEN_HOUR  = 9
MARKET_OPEN_MIN   = 15
MARKET_CLOSE_HOUR = 15
MARKET_CLOSE_MIN  = 30

# Dates to fetch if no CLI args provided
# Add dates here as needed for Phase 8 validation
DATES_TO_FETCH = [
    # Trend days
    "2026-06-12",  # Today — strong BN rally
    "2026-06-11",  # Yesterday
    "2026-06-10",  # Day before
    "2026-06-09",  # Monday

    # Recent sessions for range/event classification
    "2026-06-06",
    "2026-06-04",
    "2026-06-03",
    "2026-06-02",
    "2026-05-30",
    "2026-05-29",
    "2026-05-28",
]

OUTPUT_DIR = os.path.dirname(__file__)  # scratch/

# ─────────────────────────────────────────────────────────────────────────────
# FETCHER
# ─────────────────────────────────────────────────────────────────────────────

async def fetch_candles_for_date(date_str: str) -> list:
    """
    Fetch 1-minute candles for a specific date from Upstox public API.
    Returns list of candle dicts in standard format.
    """
    import httpx

    # Upstox historical API: /v2/historical-candle/{key}/{interval}/{to_date}/{from_date}
    # To get a single day, set from_date = to_date = that day
    # Actually Upstox uses to_date (exclusive upper) and from_date (inclusive lower)
    # so we set from = target_date, to = target_date + 1 day
    target_date = datetime.strptime(date_str, "%Y-%m-%d")
    from_date = date_str
    to_date = (target_date + timedelta(days=1)).strftime("%Y-%m-%d")

    url = f"https://api.upstox.com/v2/historical-candle/{INSTRUMENT_KEY}/{INTERVAL}/{to_date}/{from_date}"

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(url, headers={"Accept": "application/json"})

        if response.status_code != 200:
            print(f"  [FAIL] API error {response.status_code}: {response.text[:200]}")
            return []

        data = response.json()
        if "data" not in data or "candles" not in data["data"]:
            print(f"  [FAIL] Unexpected response format: {json.dumps(data)[:200]}")
            return []

        raw_candles = data["data"]["candles"]
        candles = []

        for c in raw_candles:
            # c = [timestamp_iso, open, high, low, close, volume, oi]
            dt = datetime.fromisoformat(c[0])
            if dt.tzinfo:
                dt = dt.replace(tzinfo=None)

            # Filter to market hours only (9:15 - 15:30 IST)
            time_val = dt.hour * 60 + dt.minute
            market_open = MARKET_OPEN_HOUR * 60 + MARKET_OPEN_MIN
            market_close = MARKET_CLOSE_HOUR * 60 + MARKET_CLOSE_MIN

            if time_val < market_open or time_val > market_close:
                continue

            candles.append({
                "timestamp": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "open": float(c[1]),
                "high": float(c[2]),
                "low": float(c[3]),
                "close": float(c[4]),
                "volume": float(c[5]),
            })

        # Sort chronologically (Upstox returns newest first)
        candles.sort(key=lambda x: x["timestamp"])
        return candles


async def main():
    print("\n" + "=" * 70)
    print("  BANK NIFTY CANDLE DOWNLOADER (Upstox Public API)")
    print("=" * 70)

    # Determine which dates to fetch
    if len(sys.argv) > 1:
        dates = sys.argv[1:]
    else:
        dates = DATES_TO_FETCH

    print(f"  Fetching {len(dates)} dates...")
    print()

    results = {}
    for date_str in dates:
        output_file = os.path.join(OUTPUT_DIR, f"candles_{date_str.replace('-', '')}.json")

        # Skip if already exists
        if os.path.exists(output_file):
            with open(output_file, 'r') as f:
                existing = json.load(f)
            print(f"  [OK] {date_str}: ALREADY EXISTS ({len(existing)} candles) -> {os.path.basename(output_file)}")
            results[date_str] = len(existing)
            continue

        print(f"  ... {date_str}: Fetching...", end="", flush=True)
        candles = await fetch_candles_for_date(date_str)

        if candles:
            with open(output_file, 'w') as f:
                json.dump(candles, f, indent=2)
            print(f"\r  [OK] {date_str}: {len(candles)} candles saved -> {os.path.basename(output_file)}")
            results[date_str] = len(candles)
        else:
            print(f"\r  [FAIL] {date_str}: No candles returned (holiday/weekend?)")
            results[date_str] = 0

        # Small delay to be respectful to the API
        await asyncio.sleep(0.5)

    # Summary
    print(f"\n{'-' * 70}")
    print("  SUMMARY")
    print(f"{'-' * 70}")
    total = sum(1 for v in results.values() if v > 0)
    print(f"  {total}/{len(dates)} dates with data")
    for d, count in sorted(results.items()):
        status = f"{count} candles" if count > 0 else "NO DATA"
        print(f"    {d}: {status}")

    print(f"\n  Next step: Classify these days in DAY_CATALOG in run_multi_day_validation.py")
    print(f"  Then run: python scratch/run_multi_day_validation.py\n")


if __name__ == "__main__":
    asyncio.run(main())
