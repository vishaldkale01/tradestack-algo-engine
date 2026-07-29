import sys
import os
import json
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.trend_analyzer import TrendAnalyzer
from scratch.run_multi_day_validation import DAY_CATALOG, parse_candle

SYMBOL = "NSE_INDEX|Nifty Bank"

def main():
    print("Running TRENDING Regime Debugger...")
    
    # Configuration
    settings = {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": True,
        "ENABLE_DYNAMIC_COOLDOWN":  True,
        "ENABLE_MOMENTUM_ENTRY":    False,
    }
    
    # Load all available catalog candles
    available = {}
    for date_str in DAY_CATALOG.keys():
        path = f"scratch/candles_{date_str}.json"
        if os.path.exists(path):
            with open(path, 'r') as f:
                available[date_str] = json.load(f)
                
    print(f"Loaded {len(available)} days of candle data.")
    
    trending_logs = []
    
    for date_str, candles in sorted(available.items()):
        # Fresh analyzer for each day to reset state/vwap/etc.
        analyzer = TrendAnalyzer(user_id=f"debug_{date_str}", config=settings)
        analyzer.state = {} # Clear any residual instances
        
        for raw in candles:
            candle = parse_candle(raw)
            analyzer.process_tick(SYMBOL, candle, is_index=True)
            
        trending_logs.extend(analyzer.trending_debug_logs)
        
    print(f"Collected {len(trending_logs)} TRENDING regime candles across all days.")
    
    # Write report
    report_path = "TRENDING_DEBUG_REPORT.md"
    
    lines = [
        "# TRENDING Regime Debug Report\n\n",
        "This report analyzes why the `TRENDING` regime (ADX 25 to 40) produced zero trades during the 10-day validation.\n\n",
        f"**Total TRENDING Candles:** {len(trending_logs)}  \n",
        f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  \n\n",
        "## Summary of Findings\n\n"
    ]
    
    # Count rejection reasons
    rejection_counts = {}
    eligible_setups_counts = {}
    for log in trending_logs:
        reason = log['rejection_reason']
        rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
        
        for setup in log['eligible_setups']:
            eligible_setups_counts[setup] = eligible_setups_counts.get(setup, 0) + 1
            
    lines.append("### Rejection Reasons Breakdown\n\n")
    lines.append("| Rejection Reason | Count | Percentage |\n")
    lines.append("|---|---|---|\n")
    total_candles = len(trending_logs) if len(trending_logs) > 0 else 1
    for reason, count in sorted(rejection_counts.items(), key=lambda x: x[1], reverse=True):
        pct = (count / total_candles) * 100
        lines.append(f"| {reason} | {count} | {pct:.1f}% |\n")
    lines.append("\n")
    
    lines.append("### Eligible Setups Breakdown (Triggered before filters)\n\n")
    lines.append("| Setup Name | Count |\n")
    lines.append("|---|---|\n")
    for setup, count in sorted(eligible_setups_counts.items(), key=lambda x: x[1], reverse=True):
        lines.append(f"| {setup} | {count} |\n")
    lines.append("\n")
    
    # Table of details
    lines.append("## Detailed Candle Logs\n\n")
    lines.append("| Timestamp | ADX | EMA Align | VWAP State | Base Score | Regime Weight | Final Score | Threshold | Eligible Setups | Rejection Reason |\n")
    lines.append("|---|---|---|---|---|---|---|---|---|---|\n")
    
    for log in trending_logs:
        setups_str = ", ".join(log['eligible_setups']) if log['eligible_setups'] else "None"
        lines.append(
            f"| {log['timestamp']} | {log['adx']:.1f} | {log['ema_alignment']} | {log['vwap_state']} | "
            f"{log['base_score']} | {log['regime_weight']:+d} | {log['final_score']} | {log['score_threshold']} | "
            f"{setups_str} | {log['rejection_reason']} |\n"
        )
        
    with open(report_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
        
    print(f"Report written to: {report_path}")

if __name__ == "__main__":
    main()
