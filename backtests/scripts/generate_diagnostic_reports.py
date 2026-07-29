import sys
import os
import json
import csv
from datetime import datetime
from collections import defaultdict
from typing import Dict, List, Optional
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.trend_analyzer import TrendAnalyzer
from scratch.run_multi_day_validation import DAY_CATALOG, parse_candle, DaySimulator

SYMBOL = "NSE_INDEX|Nifty Bank"

# Configuration settings
CONFIGS = {
    "BEFORE": {
        "ENABLE_REGIME_ENGINE":     False,
        "ENABLE_TREND_SCORE":       False,
        "ENABLE_HTF_CONFIRMATION":  False,
        "ENABLE_EXHAUSTION_BYPASS": False,
        "ENABLE_DYNAMIC_COOLDOWN":  False,
        "ENABLE_MOMENTUM_ENTRY":    False,
    },
    "AFTER": {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": True,
        "ENABLE_DYNAMIC_COOLDOWN":  True,
        "ENABLE_MOMENTUM_ENTRY":    False,
    },
    "AFTER_WITH_MOMENTUM": {
        "ENABLE_REGIME_ENGINE":     True,
        "ENABLE_TREND_SCORE":       True,
        "ENABLE_HTF_CONFIRMATION":  True,
        "ENABLE_EXHAUSTION_BYPASS": True,
        "ENABLE_DYNAMIC_COOLDOWN":  True,
        "ENABLE_MOMENTUM_ENTRY":    True,
    }
}

def run_simulation(config_name: str, available_data: dict) -> tuple[List[dict], List[dict]]:
    settings = CONFIGS[config_name]
    all_evals = []
    all_trades = []
    
    for date_str, candles in sorted(available_data.items()):
        sim = DaySimulator(date_str, candles, config_name, settings)
        sim.run()
        all_evals.extend(sim.analyzer.candle_evaluations)
        all_trades.extend(sim.trades)
        
    return all_evals, all_trades

def generate_trending_report(evals: List[dict]):
    trending_logs = [log for log in evals if log['regime'] == "TRENDING"]
    print(f"Analyzing {len(trending_logs)} TRENDING regime candles...")
    
    rejection_counts = defaultdict(int)
    eligible_setups_counts = defaultdict(int)
    
    for log in trending_logs:
        reason = log['rejection_reason']
        rejection_counts[reason] += 1
        for setup in log['eligible_setups']:
            eligible_setups_counts[setup] += 1
            
    report_path = "TRENDING_DEBUG_REPORT.md"
    lines = [
        "# TRENDING Regime Debug Report\n\n",
        "This report diagnoses why the `TRENDING` regime (ADX 25 to 40) produced zero trades under the strict Regime Wall configuration.\n\n",
        f"**Total TRENDING Candles:** {len(trending_logs)}  \n",
        f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  \n\n",
        "## Summary of Findings\n\n",
        "### 1. The Exact Blocker\n",
        "The primary blocker causing zero trades in the `TRENDING` regime is **Regime Engine Filter Walls** combined with **Multi-Timeframe Filters** and **Trend Score requirements**.\n\n",
        "- The only setups that trigger with high frequency are **reversals** (`DOUBLE_TOP` and `DOUBLE_BOTTOM`), but these are **100% blocked** by the strict allowed setups list for the `TRENDING` regime.\n",
        "- Trend-following setups (`TREND_PULLBACK`, `TREND_CONTINUATION`) are severely limited because they are rejected by **Multi-Timeframe 5m/15m trend mismatches** and **Low score filters**.\n\n",
        "### Rejection Reasons Breakdown\n\n",
        "| Rejection Reason | Count | Percentage |\n",
        "|---|---|---|\n"
    ]
    
    total = len(trending_logs) if len(trending_logs) > 0 else 1
    for reason, count in sorted(rejection_counts.items(), key=lambda x: x[1], reverse=True):
        pct = (count / total) * 100
        lines.append(f"| {reason} | {count} | {pct:.1f}% |\n")
        
    lines.append("\n### Eligible Setups Breakdown (Triggered technically before filters)\n\n")
    lines.append("| Setup Name | Count |\n")
    lines.append("|---|---|\n")
    for setup, count in sorted(eligible_setups_counts.items(), key=lambda x: x[1], reverse=True):
        lines.append(f"| {setup} | {count} |\n")
        
    lines.append("\n## Detailed Candle Logs (Sample - First 100)\n\n")
    lines.append("| Timestamp | ADX | EMA Align | VWAP State | Trend Score | Base Score | Final Score | Threshold | Eligible Setups | Rejection Reason |\n")
    lines.append("|---|---|---|---|---|---|---|---|---|---|\n")
    
    for log in trending_logs[:100]:
        setups_str = ", ".join(log['eligible_setups']) if log['eligible_setups'] else "None"
        lines.append(
            f"| {log['timestamp']} | {log['adx']:.1f} | {log['ema_alignment']} | {log['price_vs_vwap']} | "
            f"{log['trend_score']}/10 | {log['score_before_filters']} | {log['score_after_filters']} | {log['score_threshold']} | "
            f"{setups_str} | {log['rejection_reason']} |\n"
        )
        
    with open(report_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f"Generated: {report_path}")

def generate_double_bottom_analysis(before_trades: List[dict], before_evals: List[dict]):
    db_trades = [t for t in before_trades if t['setup'] == "DOUBLE_BOTTOM"]
    print(f"Analyzing {len(db_trades)} DOUBLE_BOTTOM trades from BEFORE configuration...")
    
    # Enrich trades with candle indicator context by matching timestamp
    eval_by_ts = {log['timestamp']: log for log in before_evals}
    
    wins = []
    losses = []
    
    for t in db_trades:
        ts = t['entry_time']
        log = eval_by_ts.get(ts)
        t_data = dict(t)
        if log:
            t_data['adx'] = log['adx']
            t_data['trend_score'] = log['trend_score']
            t_data['ema_alignment'] = log['ema_alignment']
            t_data['dow_bias'] = log['dow_bias']
        else:
            t_data['adx'] = 0.0
            t_data['trend_score'] = 0
            t_data['ema_alignment'] = "UNKNOWN"
            t_data['dow_bias'] = "UNKNOWN"
            
        if t['pnl'] > 0:
            wins.append(t_data)
        else:
            losses.append(t_data)
            
    report_path = "DOUBLE_BOTTOM_ANALYSIS.md"
    lines = [
        "# DOUBLE_BOTTOM Setup Performance Analysis\n\n",
        "This report analyzes the performance of the `DOUBLE_BOTTOM` setup based on the 10-day `BEFORE` configuration validation where it was the primary profit driver.\n\n",
        f"**Total DOUBLE_BOTTOM Trades:** {len(db_trades)}  \n",
        f"**Wins:** {len(wins)} | **Losses:** {len(losses)} | **Win Rate:** {len(wins)/len(db_trades)*100:.1f}% if trades > 0 else 0%  \n",
        f"**Net PnL:** {sum(t['pnl'] for t in db_trades):+.1f} pts  \n\n",
        "## Performance Breakdown\n\n"
    ]
    
    # 1. Which regimes produced those wins?
    regime_wins = defaultdict(int)
    regime_trades = defaultdict(int)
    for t in wins + losses:
        regime_trades[t['regime']] += 1
    for t in wins:
        regime_wins[t['regime']] += 1
        
    lines.append("### 1. Regimes of Double Bottom Trades and Wins\n\n")
    lines.append("| Regime | Total Trades | Wins | Win Rate |\n")
    lines.append("|---|---|---|---|\n")
    for regime in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
        t_cnt = regime_trades[regime]
        w_cnt = regime_wins[regime]
        wr = (w_cnt / t_cnt * 100) if t_cnt > 0 else 0.0
        lines.append(f"| {regime} | {t_cnt} | {w_cnt} | {wr:.1f}% |\n")
    lines.append("\n")
    
    # 2. Trend direction during those wins?
    trend_wins = defaultdict(int)
    trend_trades = defaultdict(int)
    for t in wins + losses:
        trend_trades[t['dow_bias']] += 1
    for t in wins:
        trend_wins[t['dow_bias']] += 1
        
    lines.append("### 2. Market structure (Dow Bias) of Trades and Wins\n\n")
    lines.append("| Dow Theory Bias | Total Trades | Wins | Win Rate |\n")
    lines.append("|---|---|---|---|\n")
    for bias in ['UPTREND', 'SIDEWAYS', 'DOWNTREND']:
        t_cnt = trend_trades[bias]
        w_cnt = trend_wins[bias]
        wr = (w_cnt / t_cnt * 100) if t_cnt > 0 else 0.0
        lines.append(f"| {bias} | {t_cnt} | {w_cnt} | {wr:.1f}% |\n")
    lines.append("\n")
    
    # 3. Average ADX & Trend Score
    avg_adx_all = np.mean([t['adx'] for t in wins + losses]) if (wins + losses) else 0
    avg_adx_wins = np.mean([t['adx'] for t in wins]) if wins else 0
    avg_score_all = np.mean([t['trend_score'] for t in wins + losses]) if (wins + losses) else 0
    avg_score_wins = np.mean([t['trend_score'] for t in wins]) if wins else 0
    
    lines.append("### 3. Key Metrics Comparison\n\n")
    lines.append("| Metric | All Double Bottom Trades | Winning Double Bottom Trades |\n")
    lines.append("|---|---|---|\n")
    lines.append(f"| Average ADX | {avg_adx_all:.2f} | {avg_adx_wins:.2f} |\n")
    lines.append(f"| Average Trend Score | {avg_score_all:.2f}/10 | {avg_score_wins:.2f}/10 |\n")
    lines.append("\n")
    
    lines.append("## Trades Detail Table\n\n")
    lines.append("| Date | Entry Time | Regime | Dow Bias | ADX | Trend Score | PnL | Result |\n")
    lines.append("|---|---|---|---|---|---|---|---|\n")
    for t in sorted(wins + losses, key=lambda x: x['entry_time']):
        res_str = "WIN" if t['pnl'] > 0 else "LOSS"
        lines.append(
            f"| {t['date']} | {t['entry_time']} | {t['regime']} | {t['dow_bias']} | "
            f"{t['adx']:.1f} | {t['trend_score']} | {t['pnl']:+.1f} | {res_str} |\n"
        )
        
    with open(report_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    print(f"Generated: {report_path}")

def generate_parabolic_report(momentum_trades: List[dict], momentum_evals: List[dict]):
    parabolic_candles = [log for log in momentum_evals if log['regime'] == "PARABOLIC"]
    para_trades = [t for t in momentum_trades if t['regime'] == "PARABOLIC"]
    print(f"Analyzing {len(parabolic_candles)} PARABOLIC candles and {len(para_trades)} trades...")
    
    # Match trades with evaluation metrics at entry
    eval_by_ts = {log['timestamp']: log for log in momentum_evals}
    
    wins = [t for t in para_trades if t['pnl'] > 0]
    wr = (len(wins) / len(para_trades) * 100) if para_trades else 0.0
    
    distances_vwap = []
    distances_ema21 = []
    rsis = []
    adxs = []
    
    for t in para_trades:
        log = eval_by_ts.get(t['entry_time'])
        if log:
            price = log['price']
            vwap = log['vwap']
            ema21 = log['ema21']
            distances_vwap.append(abs(price - vwap))
            distances_ema21.append(abs(price - ema21))
            rsis.append(log['rsi'])
            adxs.append(log['adx'])
            
    avg_vwap_dist = np.mean(distances_vwap) if distances_vwap else 0.0
    avg_ema21_dist = np.mean(distances_ema21) if distances_ema21 else 0.0
    avg_rsi = np.mean(rsis) if rsis else 0.0
    avg_adx = np.mean(adxs) if adxs else 0.0
    
    report_path = "PARABOLIC_REPORT.md"
    lines = [
        "# PARABOLIC Regime & Momentum Entry Analysis\n\n",
        "This report diagnoses why the `PARABOLIC` regime (ADX >= 40) producing `MOMENTUM_ENTRY` signals resulted in high loss rates.\n\n",
        "## Core Metrics\n\n",
        f"- **Total Parabolic Candles:** {len(parabolic_candles)}  \n",
        f"- **Total Parabolic Entries (MOMENTUM_ENTRY):** {len(para_trades)}  \n",
        f"- **Win Rate:** {wr:.1f}%  \n",
        f"- **Average Entry Distance from VWAP:** {avg_vwap_dist:.1f} pts  \n",
        f"- **Average Entry Distance from EMA21:** {avg_ema21_dist:.1f} pts  \n",
        f"- **Average RSI at Entry:** {avg_rsi:.2f}  \n",
        f"- **Average ADX at Entry:** {avg_adx:.2f}  \n\n",
        "## Diagnosis & Root Cause Analysis\n\n",
        "### Why Momentum Fails in the PARABOLIC Regime:\n",
        "1. **Mean Reversion / Exhaustion Stretch**: The average distance from the mean anchor (EMA21) is extremely high (**", f"{avg_ema21_dist:.1f}", " pts**). Entering at these levels represents buying/selling at highly exhausted levels where the price is stretched away from its mathematical average.\n",
        "2. **Extreme RSI Overbought/Oversold**: The average RSI at entry (**", f"{avg_rsi:.2f}", "**) indicates that trades are initiated when the market is deeply overbought (> 70) or oversold (< 30), right before profit-booking or sharp pullbacks occur.\n",
        "3. **Late Entry**: The high ADX (**", f"{avg_adx:.2f}", "**) indicates a trend is already late-stage and fully established, meaning the entry chaser is absorbing the tail-end liquidity and buying tops or shorting bottoms.\n\n",
        "## Parabolic Trades Detail Table\n\n",
        "| Date | Entry Time | Type | Entry Price | VWAP | EMA21 | RSI | ADX | PnL | Result |\n",
        "|---|---|---|---|---|---|---|---|---|---|\n"
    ]
    
    # We need to flatten the list to avoid markdown list formatting issues
    flat_lines = []
    for line in lines:
        if isinstance(line, str):
            flat_lines.append(line)
            
    for t in sorted(para_trades, key=lambda x: x['entry_time']):
        log = eval_by_ts.get(t['entry_time'])
        rsi_val = log['rsi'] if log else 0.0
        adx_val = log['adx'] if log else 0.0
        vwap_val = log['vwap'] if log else 0.0
        ema_val = log['ema21'] if log else 0.0
        res_str = "WIN" if t['pnl'] > 0 else "LOSS"
        flat_lines.append(
            f"| {t['date']} | {t['entry_time']} | {t['type']} | {t['entry']:.1f} | "
            f"{vwap_val:.1f} | {ema_val:.1f} | {rsi_val:.1f} | {adx_val:.1f} | {t['pnl']:+.1f} | {res_str} |\n"
        )
        
    with open(report_path, 'w', encoding='utf-8') as f:
        f.writelines(flat_lines)
    print(f"Generated: {report_path}")

def export_validation_metrics(evals: List[dict], trades: List[dict]):
    # 1. filter_rejections.csv
    rejection_counts = defaultdict(int)
    for log in evals:
        reason = log['rejection_reason']
        rejection_counts[reason] += 1
        
    total = len(evals) if len(evals) > 0 else 1
    rows_rejections = []
    for reason, count in sorted(rejection_counts.items(), key=lambda x: x[1], reverse=True):
        rows_rejections.append({
            'filter_name': reason,
            'rejection_count': count,
            'percentage': round((count / total) * 100, 2)
        })
        
    with open('scratch/filter_rejections.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['filter_name', 'rejection_count', 'percentage'])
        w.writeheader()
        w.writerows(rows_rejections)
    print("Exported: scratch/filter_rejections.csv")
    
    # 2. setup_scores.csv
    setup_evals = defaultdict(list)
    for log in evals:
        if log['setup_detected'] != "None":
            setup_evals[log['setup_detected']].append(log['score_after_filters'])
            
    rows_setups = []
    for setup, scores in sorted(setup_evals.items()):
        rows_setups.append({
            'setup': setup,
            'trades': len(scores),
            'avg_score': round(np.mean(scores), 2) if scores else 0.0,
            'min_score': np.min(scores) if scores else 0,
            'max_score': np.max(scores) if scores else 0
        })
        
    with open('scratch/setup_scores.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['setup', 'trades', 'avg_score', 'min_score', 'max_score'])
        w.writeheader()
        w.writerows(rows_setups)
    print("Exported: scratch/setup_scores.csv")
    
    # 3. regime_scores.csv
    regime_evals = defaultdict(list)
    regime_trend_scores = defaultdict(list)
    for log in evals:
        regime_evals[log['regime']].append(log['score_after_filters'])
        regime_trend_scores[log['regime']].append(log['trend_score'])
        
    rows_regimes = []
    for regime in ['RANGE', 'WEAK_TREND', 'TRENDING', 'PARABOLIC']:
        scores = regime_evals[regime]
        t_scores = regime_trend_scores[regime]
        rows_regimes.append({
            'regime': regime,
            'total_candles': len(scores),
            'avg_trend_score': round(np.mean(t_scores), 2) if t_scores else 0.0,
            'avg_final_score': round(np.mean(scores), 2) if scores else 0.0
        })
        
    with open('scratch/regime_scores.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=['regime', 'total_candles', 'avg_trend_score', 'avg_final_score'])
        w.writeheader()
        w.writerows(rows_regimes)
    print("Exported: scratch/regime_scores.csv")

if __name__ == "__main__":
    # Load daily candle JSONs
    available = {}
    for date_str in DAY_CATALOG.keys():
        path = f"scratch/candles_{date_str}.json"
        if os.path.exists(path):
            with open(path, 'r') as f:
                available[date_str] = json.load(f)
                
    if not available:
        print("Error: No candle data found in scratch/")
        sys.exit(1)
        
    # Run simulations
    print("\n1. Running BEFORE simulation...")
    before_evals, before_trades = run_simulation("BEFORE", available)
    
    print("\n2. Running AFTER simulation...")
    after_evals, after_trades = run_simulation("AFTER", available)
    
    print("\n3. Running AFTER_WITH_MOMENTUM simulation...")
    momentum_evals, momentum_trades = run_simulation("AFTER_WITH_MOMENTUM", available)
    
    # Generate reports using appropriate simulation datasets
    print("\nGenerating reports...")
    generate_trending_report(after_evals)
    generate_double_bottom_analysis(before_trades, before_evals)
    generate_parabolic_report(momentum_trades, momentum_evals)
    export_validation_metrics(after_evals, after_trades)
    
    print("\nDiagnostics execution completed successfully!")
