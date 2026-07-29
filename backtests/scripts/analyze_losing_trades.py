import asyncio
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone, time
from zoneinfo import ZoneInfo
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv
from bson import ObjectId

sys.stdout.reconfigure(encoding='utf-8')

# Resolve paths
script_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(script_dir)
load_dotenv(os.path.join(project_root, ".env"))

def to_ist_naive(dt_val):
    if dt_val is None:
        return None
    if isinstance(dt_val, dict) and '$date' in dt_val:
        val = dt_val['$date']
        clean_ts = val.replace('Z', '').split('.')[0]
        if 'T' in clean_ts:
            return datetime.fromisoformat(clean_ts)
        else:
            return datetime.strptime(clean_ts, "%Y-%m-%d %H:%M:%S")
    elif isinstance(dt_val, datetime):
        return dt_val
    elif isinstance(dt_val, str):
        clean_ts = dt_val.replace('Z', '').split('.')[0]
        if 'T' in clean_ts:
            return datetime.fromisoformat(clean_ts)
        else:
            return datetime.strptime(clean_ts, "%Y-%m-%d %H:%M:%S")
    return None

async def analyze():
    mongodb_uri = os.getenv("MONGODB_URI")
    client = AsyncIOMotorClient(mongodb_uri)
    db = client.get_default_database()
    col = db['trades']
    
    # Query trades from June 16 to June 24
    cursor = col.find({})
    all_trades = await cursor.to_list(length=1000)
    
    phase_trades = []
    phase_start_date = "2026-06-16"
    phase_end_date = "2026-06-24"
    
    for t in all_trades:
        entry_time = t.get('entry', {}).get('time') or t.get('entryTime')
        if entry_time:
            dt_ist = to_ist_naive(entry_time)
            if dt_ist:
                date_str = dt_ist.strftime('%Y-%m-%d')
                if phase_start_date <= date_str <= phase_end_date:
                    phase_trades.append((dt_ist, t))
                    
    print(f"Total trades in Phase 13B (Sessions 1-7): {len(phase_trades)}")
    
    losing_trades = []
    winning_trades = []
    
    for dt_ist, t in phase_trades:
        pnl = t.get('pnl', {}).get('absolute', 0.0) or t.get('pnl', 0.0)
        if isinstance(pnl, dict):
            pnl = pnl.get('absolute', 0.0)
            
        status = t.get('status')
        if status == 'CLOSED':
            if pnl < -1.0: # Filter actual losses, not scratches
                losing_trades.append((dt_ist, pnl, t))
            elif pnl > 1.0:
                winning_trades.append((dt_ist, pnl, t))
                
    print(f"Losing trades (PnL < -1.0): {len(losing_trades)}")
    print(f"Winning trades (PnL > 1.0): {len(winning_trades)}")
    
    # Patterns to analyze in losing trades:
    # 1. Setup distribution
    setup_losses = defaultdict(int)
    setup_loss_amount = defaultdict(float)
    
    # 2. Time distribution (morning vs afternoon)
    hour_losses = defaultdict(int)
    time_of_day_losses = defaultdict(int) # E.g. "Morning (09:15-10:15)", "Afternoon (14:30-15:30)"
    
    # 3. Regime distribution
    regime_losses = defaultdict(int)
    
    # 4. Option Type (CALL vs PUT)
    type_losses = defaultdict(int)
    
    # 5. Exit Reason
    exit_reasons = defaultdict(int)
    
    # 6. Trade Duration (minutes)
    durations = []
    
    # Cache signals for regime retrieval
    for dt_ist, pnl, t in losing_trades:
        # Setup
        setup = "UNKNOWN"
        regime = "UNKNOWN"
        signal_id = t.get('entry', {}).get('signal_id') or t.get('signalObjectId')
        if signal_id:
            sig_oid = ObjectId(signal_id) if isinstance(signal_id, str) else signal_id
            sig_doc = await db['signals'].find_one({"_id": sig_oid})
            if sig_doc:
                sig_data = sig_doc.get('signal_data', {})
                setup = sig_data.get('setup', 'UNKNOWN')
                # Regime might be logged in signal or log. In code, the state has the regime.
                # Let's check if the signal document has regime or if we can extract it from log.
                # We can also check if the trade has a regime or if the signal document has indicators like ADX or regime.
                regime = sig_doc.get('regime', 'UNKNOWN')
                # Check if regime is inside signal_data or root
                if regime == 'UNKNOWN' and 'market_regime' in sig_doc:
                    regime = sig_doc['market_regime']
                if regime == 'UNKNOWN' and 'regime' in sig_data:
                    regime = sig_data['regime']
                    
        if setup == "UNKNOWN":
            setup = t.get('setup', 'UNKNOWN')
            
        setup_losses[setup] += 1
        setup_loss_amount[setup] += pnl
        
        # Time
        hour_str = dt_ist.strftime('%H:00')
        hour_losses[hour_str] += 1
        
        t_ist = dt_ist.time()
        if time(9, 15) <= t_ist <= time(10, 15):
            time_of_day_losses["Morning Open (09:15 - 10:15)"] += 1
        elif time(14, 30) <= t_ist <= time(15, 30):
            time_of_day_losses["Late Afternoon (14:30 - 15:30)"] += 1
        else:
            time_of_day_losses["Other / Out of Bounds"] += 1
            
        # Option Type
        trade_type = t.get('trade_type') or t.get('tradeType', 'UNKNOWN')
        type_losses[trade_type] += 1
        
        # Exit Reason
        exit_data = t.get('exit', {})
        exit_reason = "UNKNOWN"
        if isinstance(exit_data, dict):
            exit_reason = exit_data.get('reason', 'UNKNOWN')
            exit_time = exit_data.get('time')
        else:
            exit_reason = t.get('exitReason', 'UNKNOWN')
            exit_time = t.get('exitTime')
            
        exit_reasons[exit_reason] += 1
        
        # Duration
        if exit_time:
            dt_exit = to_ist_naive(exit_time)
            if dt_exit:
                duration_mins = (dt_exit - dt_ist).total_seconds() / 60.0
                durations.append(duration_mins)
                
        # Retrieve regime from log file if still UNKNOWN
        # We can approximate regime if we know the date.
        # S1: RANGE, S2: TRENDING/RANGE, S3: WEAK_TREND, etc.
        # But let's see if we can find any regime patterns.
        
    print("\n=== SETUP DISTRIBUTION OF LOSSES ===")
    for s, count in sorted(setup_losses.items(), key=lambda x: x[1], reverse=True):
        avg_loss = setup_loss_amount[s] / count
        print(f"  * {s:<20}: {count:>2} losses | Total Loss: Rs.{setup_loss_amount[s]:>+8,.2f} | Avg Loss: Rs.{avg_loss:>+8,.2f}")
        
    print("\n=== ENTRY TIME (IST HOUR) OF LOSSES ===")
    for h, count in sorted(hour_losses.items()):
        print(f"  * {h}: {count} losses")
        
    print("\n=== TIME OF DAY SEGMENT OF LOSSES ===")
    for seg, count in sorted(time_of_day_losses.items(), key=lambda x: x[1], reverse=True):
        print(f"  * {seg:<32}: {count} losses")
        
    print("\n=== OPTION TYPE OF LOSSES ===")
    for t_type, count in sorted(type_losses.items()):
        print(f"  * {t_type:<8}: {count} losses")
        
    print("\n=== EXIT REASON OF LOSSES ===")
    for r, count in sorted(exit_reasons.items(), key=lambda x: x[1], reverse=True):
        print(f"  * {r:<25}: {count} losses")
        
    if durations:
        avg_duration = sum(durations) / len(durations)
        print(f"\n=== LOSS TRADE DURATIONS ===")
        print(f"  * Avg Duration: {avg_duration:.2f} minutes")
        print(f"  * Min Duration: {min(durations):.2f} minutes")
        print(f"  * Max Duration: {max(durations):.2f} minutes")
        
    # Analyze correlation between VWAP_BOUNCE and Morning Open
    # How many of the VWAP_BOUNCE losses occurred in the morning?
    vwap_morning_losses = 0
    vwap_afternoon_losses = 0
    for dt_ist, pnl, t in losing_trades:
        setup = "UNKNOWN"
        signal_id = t.get('entry', {}).get('signal_id') or t.get('signalObjectId')
        if signal_id:
            sig_oid = ObjectId(signal_id) if isinstance(signal_id, str) else signal_id
            sig_doc = await db['signals'].find_one({"_id": sig_oid})
            if sig_doc:
                setup = sig_doc.get('signal_data', {}).get('setup', 'UNKNOWN')
        if setup == "UNKNOWN":
            setup = t.get('setup', 'UNKNOWN')
            
        if setup == 'VWAP_BOUNCE':
            t_ist = dt_ist.time()
            if time(9, 15) <= t_ist <= time(10, 15):
                vwap_morning_losses += 1
            elif time(14, 30) <= t_ist <= time(15, 30):
                vwap_afternoon_losses += 1
                
    print(f"\n=== VWAP_BOUNCE LOSS CORRELATION ===")
    print(f"  * VWAP_BOUNCE losses in Morning Open (09:15 - 10:15)  : {vwap_morning_losses}")
    print(f"  * VWAP_BOUNCE losses in Late Afternoon (14:30 - 15:30): {vwap_afternoon_losses}")
    
    client.close()

if __name__ == "__main__":
    asyncio.run(analyze())
