"""
ADX Threshold Backtest Analysis
================================
Compares trading performance for ADX < 25 vs ADX >= 25
across all available trade data (trades.json + trades_today.json).

Only considers CLOSED trades with valid PnL data.
"""

import json
import os
from datetime import datetime

LOGS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")

def load_trades(filepath):
    """Load trades from a MongoDB-exported JSON file."""
    with open(filepath, 'r', encoding='utf-8') as f:
        return json.load(f)

def extract_trade_info(trade):
    """Extract relevant fields from a trade record."""
    status = trade.get("status", "")
    pnl_data = trade.get("pnl", {})
    absolute_pnl = pnl_data.get("absolute", 0)
    
    # Get signal data from the result array
    results = trade.get("result", [])
    if not results:
        return None
    
    signal_data = results[0].get("signal_data", {})
    adx = signal_data.get("adx", None)
    setup = signal_data.get("setup", "UNKNOWN")
    signal = signal_data.get("signal", "UNKNOWN")
    confidence = signal_data.get("confidence", 0)
    
    # Get entry/exit info
    entry = trade.get("entry", {})
    exit_info = trade.get("exit", {})
    entry_time = entry.get("time", {}).get("$date", "")
    exit_reason = exit_info.get("reason", "")
    
    trade_type = trade.get("trade_type", "")
    label = trade.get("label", "")
    
    return {
        "id": trade.get("id", ""),
        "status": status,
        "adx": adx,
        "pnl": absolute_pnl,
        "setup": setup,
        "signal": signal,
        "confidence": confidence,
        "trade_type": trade_type,
        "label": label,
        "entry_time": entry_time,
        "exit_reason": exit_reason,
    }

def classify_result(pnl):
    """Classify trade as WIN, LOSS, or BREAKEVEN."""
    if pnl > 0:
        return "WIN"
    elif pnl < 0:
        return "LOSS"
    return "BREAKEVEN"

def compute_metrics(trades):
    """Compute win rate, profit factor, total PnL for a list of trades."""
    total = len(trades)
    if total == 0:
        return {
            "total": 0, "wins": 0, "losses": 0, "breakeven": 0,
            "win_rate": 0, "profit_factor": 0, "total_pnl": 0,
            "avg_win": 0, "avg_loss": 0, "gross_profit": 0, "gross_loss": 0,
        }
    
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] < 0]
    breakeven = [t for t in trades if t["pnl"] == 0]
    
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    total_pnl = sum(t["pnl"] for t in trades)
    
    win_rate = (len(wins) / total) * 100 if total > 0 else 0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float('inf') if gross_profit > 0 else 0
    avg_win = gross_profit / len(wins) if wins else 0
    avg_loss = gross_loss / len(losses) if losses else 0
    
    return {
        "total": total,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(breakeven),
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "total_pnl": total_pnl,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
    }

def print_metrics(label, metrics):
    """Pretty-print metrics block."""
    print(f"\n{'='*60}")
    print(f"  {label}")
    print(f"{'='*60}")
    print(f"  Total Signals:    {metrics['total']}")
    print(f"  Wins:             {metrics['wins']}")
    print(f"  Losses:           {metrics['losses']}")
    print(f"  Breakeven:        {metrics['breakeven']}")
    print(f"  Win Rate:         {metrics['win_rate']:.1f}%")
    pf_str = f"{metrics['profit_factor']:.2f}" if metrics['profit_factor'] != float('inf') else "INF"
    print(f"  Profit Factor:    {pf_str}")
    print(f"  Total PnL:        Rs.{metrics['total_pnl']:,.2f}")
    print(f"  Gross Profit:     Rs.{metrics['gross_profit']:,.2f}")
    print(f"  Gross Loss:       Rs.{metrics['gross_loss']:,.2f}")
    print(f"  Avg Win:          Rs.{metrics['avg_win']:,.2f}")
    print(f"  Avg Loss:         Rs.{metrics['avg_loss']:,.2f}")
    print(f"{'='*60}")

def print_trade_detail(trades, label):
    """Print individual trade breakdown."""
    print(f"\n--- {label} - Individual Trades ---")
    print(f"{'#':<3} {'Date':<22} {'Setup':<22} {'Signal':<10} {'ADX':<8} {'Conf':<5} {'PnL':>12} {'Exit Reason':<18} {'Result'}")
    print("-" * 120)
    for i, t in enumerate(sorted(trades, key=lambda x: x['entry_time']), 1):
        date_str = t['entry_time'][:19].replace('T', ' ') if t['entry_time'] else 'N/A'
        result = classify_result(t['pnl'])
        emoji = "WIN" if result == "WIN" else ("LOSS" if result == "LOSS" else "BE")
        print(f"{i:<3} {date_str:<22} {t['setup']:<22} {t['signal']:<10} {t['adx']:<8.2f} {t['confidence']:<5} Rs.{t['pnl']:>10,.2f} {t['exit_reason']:<18} {emoji}")

def main():
    # Load all trade data
    all_trades_raw = []
    
    trades_file = os.path.join(LOGS_DIR, "upstox_trading.trades.json")
    trades_today_file = os.path.join(LOGS_DIR, "upstox_trading.trades_today.json")
    
    files_loaded = []
    for filepath in [trades_file, trades_today_file]:
        if os.path.exists(filepath):
            data = load_trades(filepath)
            all_trades_raw.extend(data)
            files_loaded.append(os.path.basename(filepath))
    
    print(f"\n{'#'*60}")
    print(f"  ADX THRESHOLD BACKTEST ANALYSIS")
    print(f"  Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'#'*60}")
    print(f"\nData Sources: {', '.join(files_loaded)}")
    print(f"Total raw records loaded: {len(all_trades_raw)}")
    
    # Deduplicate by trade ID
    seen_ids = set()
    unique_trades_raw = []
    for t in all_trades_raw:
        tid = t.get("id", "")
        if tid and tid not in seen_ids:
            seen_ids.add(tid)
            unique_trades_raw.append(t)
    
    print(f"Unique trades after dedup: {len(unique_trades_raw)}")
    
    # Extract and filter to CLOSED trades with valid ADX
    all_trades = []
    skipped_open = 0
    skipped_no_adx = 0
    
    for raw in unique_trades_raw:
        info = extract_trade_info(raw)
        if info is None:
            continue
        if info["status"] != "CLOSED":
            skipped_open += 1
            continue
        if info["adx"] is None:
            skipped_no_adx += 1
            continue
        all_trades.append(info)
    
    print(f"Closed trades with valid ADX: {len(all_trades)}")
    print(f"Skipped (still open/submitted): {skipped_open}")
    print(f"Skipped (no ADX data): {skipped_no_adx}")
    
    # Date range
    dates = [t['entry_time'][:10] for t in all_trades if t['entry_time']]
    if dates:
        print(f"Date Range: {min(dates)} to {max(dates)}")
        unique_dates = sorted(set(dates))
        print(f"Trading Days: {len(unique_dates)}")
    
    # =====================================================
    # SPLIT BY ADX THRESHOLD = 25
    # =====================================================
    ADX_THRESHOLD = 25.0
    
    low_adx = [t for t in all_trades if t["adx"] < ADX_THRESHOLD]
    high_adx = [t for t in all_trades if t["adx"] >= ADX_THRESHOLD]
    
    low_metrics = compute_metrics(low_adx)
    high_metrics = compute_metrics(high_adx)
    all_metrics = compute_metrics(all_trades)
    
    # Print summary
    print_metrics(f"ALL TRADES (No ADX Filter)", all_metrics)
    print_metrics(f"ADX < {ADX_THRESHOLD} (Low Trend Strength)", low_metrics)
    print_metrics(f"ADX >= {ADX_THRESHOLD} (High Trend Strength)", high_metrics)
    
    # Print individual trades
    print_trade_detail(low_adx, f"ADX < {ADX_THRESHOLD}")
    print_trade_detail(high_adx, f"ADX >= {ADX_THRESHOLD}")
    
    # =====================================================
    # ADDITIONAL: BREAKDOWN BY SETUP TYPE WITHIN ADX BANDS
    # =====================================================
    print(f"\n\n{'='*60}")
    print(f"  SETUP-LEVEL BREAKDOWN BY ADX BAND")
    print(f"{'='*60}")
    
    for band_label, band_trades in [(f"ADX < {ADX_THRESHOLD}", low_adx), (f"ADX >= {ADX_THRESHOLD}", high_adx)]:
        setups = {}
        for t in band_trades:
            s = t["setup"]
            if s not in setups:
                setups[s] = []
            setups[s].append(t)
        
        print(f"\n--- {band_label} ---")
        print(f"{'Setup':<25} {'Count':<7} {'Wins':<6} {'Losses':<8} {'Win%':<8} {'PnL':>12}")
        print("-" * 75)
        for setup_name in sorted(setups.keys()):
            st = setups[setup_name]
            sm = compute_metrics(st)
            print(f"{setup_name:<25} {sm['total']:<7} {sm['wins']:<6} {sm['losses']:<8} {sm['win_rate']:<8.1f} Rs.{sm['total_pnl']:>10,.2f}")
    
    # =====================================================
    # MULTI-THRESHOLD SENSITIVITY ANALYSIS
    # =====================================================
    print(f"\n\n{'='*60}")
    print(f"  ADX THRESHOLD SENSITIVITY ANALYSIS")
    print(f"{'='*60}")
    print(f"{'Threshold':<12} {'Below#':<8} {'Below Win%':<12} {'Below PnL':>14} {'Above#':<8} {'Above Win%':<12} {'Above PnL':>14}")
    print("-" * 90)
    
    for thresh in [15, 18, 20, 22, 25, 28, 30]:
        below = [t for t in all_trades if t["adx"] < thresh]
        above = [t for t in all_trades if t["adx"] >= thresh]
        bm = compute_metrics(below)
        am = compute_metrics(above)
        print(f"ADX {thresh:<8} {bm['total']:<8} {bm['win_rate']:<12.1f} Rs.{bm['total_pnl']:>12,.2f} {am['total']:<8} {am['win_rate']:<12.1f} Rs.{am['total_pnl']:>12,.2f}")
    
    # =====================================================
    # VERDICT
    # =====================================================
    print(f"\n\n{'='*60}")
    print(f"  VERDICT")
    print(f"{'='*60}")
    
    if high_metrics['total'] > 0 and low_metrics['total'] > 0:
        pnl_diff = high_metrics['total_pnl'] - low_metrics['total_pnl']
        wr_diff = high_metrics['win_rate'] - low_metrics['win_rate']
        
        print(f"  PnL difference (High - Low ADX): Rs.{pnl_diff:,.2f}")
        print(f"  Win rate difference: {wr_diff:+.1f}%")
        
        if high_metrics['win_rate'] > low_metrics['win_rate'] and high_metrics['total_pnl'] > low_metrics['total_pnl']:
            print(f"\n  ADX >= 25 outperforms on BOTH win rate and total PnL.")
            print(f"  The filter appears supported by data.")
        elif low_metrics['total_pnl'] > 0:
            print(f"\n  WARNING: ADX < 25 trades are NET PROFITABLE (Rs.{low_metrics['total_pnl']:,.2f})")
            print(f"  Applying a hard ADX >= 25 filter would REMOVE profitable trades.")
            print(f"  Consider a softer approach (e.g., reduced position size, higher confidence requirement).")
        else:
            print(f"\n  ADX < 25 trades are net negative. The filter would help.")
    
    print(f"\n{'#'*60}")
    print(f"  END OF REPORT")
    print(f"{'#'*60}\n")

if __name__ == "__main__":
    main()
